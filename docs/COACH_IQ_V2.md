# Coach IQ v2 and coach profiles (2026-12-01)

Lucas: "i saw Jhye Clark 0 on field.. does coach IQ account for deliberate
manouvers where you put a 0 on field to get the highest scoring sub that does
well..? all that kind of stuff...? like some of it doesnt seem well thought
out...? and where are the changes per week, total changes, like more coach
data, better more nuanced insights into the coaches based on what we do, how
we strategise etc. please... no wrong data"

## What was wrong (checked on a prod copy, 2026 season)
- The IQ number itself already counted emergency call-ups (banked includes
  them; round sums reconcile with round_score for all 150 club-rounds).
- The "calls" were wrong: they compared the best side with the NAMED 23, not
  the 23 that counted. jpod31 R16 named Jhye Clark (out) at FWD, Riley
  Thilthorpe (96) came on as emergency, and the page told jpod31 to play
  Thilthorpe instead of Clark. 11 of 119 calls shown named a player who had
  already come on.
- 53 of 119 "should have played" players were in that club's 7s side that
  round. The 7s is its own competition (7 players, max 2 aged 24+), so a 7s
  pick was scored as a selection blunder.
- Calls were paired by rank ("X in for Y") without regard to position, so
  some pairs were not a swap the coach could make.

## Checklist
- [x] Counted 23 from round_score.breakdown (covered zeros out, emergencies in)
- [x] Best side drawn from players not in the club's 7s that round; the 7s
      cost is its own number
- [x] Calls shown as two lists (should have played / played instead), no
      false pairing
- [x] Changes per week and total changes (players into the 23 vs last week),
      split chosen (the man dropped played that round) and forced
- [x] Points the changes gained (ins' scores less outs' scores that round)
- [x] Emergency call-ups: times, points; zeros named with cover vs no cover,
      bye players named
- [x] Flex use, players used, ever-presents
- [x] Where the 23's points came from (first draft, later drafts, trades, SSP)
- [x] Points by line, round score spread
- [x] Coaching styles table, every club side by side; per-club week by week
- [x] Column facts use the corrected calls; rewrite 2026 columns that
      quoted a wrong call
- [x] Tests, build, deploy, check prod

## Also found and fixed on the way
- 2026 Opening Round: four clubs' saved lineups were edited after the round,
  so they no longer match the 23 that scored. Coach IQ now reads the scored
  23 from the breakdown. (Opening Round is not judged.)
- Charlies Demons 2026 R2: Connor MacDonald's 76 arrived after the round was
  scored (saved 0). Not rescored; Coach IQ reads him as banked (0) and does
  not call him a player left out.
- Past seasons named players by their club NOW. 40 players changed clubs in
  the 2026 trade period. Fixed in the Column facts (15 of 25 published 2026
  columns named a wrong club, e.g. "Lachie Neale (Collingwood)"; all 2026
  columns rewritten), the Season Review player cards and bye strips, and the
  win probability star badge.

## Numbers (2026, prod copy 2026-12-01)
- All 150 club-rounds: counted 23 + captain bonus = saved score, exactly.
- Before: 11 of 119 calls shown named a player who had come on; 53 named a
  7s player.
