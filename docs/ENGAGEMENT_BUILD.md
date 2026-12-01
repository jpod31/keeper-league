# Engagement build (asked 2026-12-01, night before the off-season draft)

Lucas picked six from the engagement list. His words in quotes. Nothing here
may touch the draft room before the draft (Wed 2 Dec 7pm). No live AFL games
until March, so everything is proven on 2026 data.

## 1. Live win probability
Each matchup gets a live chance-of-winning line that moves as players score,
simulated from who is left to play. After the game the chart is the story of
the match ("X's third quarter took you from 31% to 58%").
- [x] Model: each player's remaining score from his projection and game time left
- [x] Snapshots stored through each live round (a timeline to draw)
- [x] Chart on the matchup / gameday page, with the swing moments named
- [x] Proof on a 2026 round replayed

## 6. League columnist ("really in depth")
A real Monday column written from the round's data: scores, records broken,
honours, the closest result, who left points on the bench, ladder movement,
7s, trades. Published to Activity, pushed to phones.
- [x] Facts pack per round (every number checked, nothing invented)
- [x] Article written by the model (OpenAI, the site's existing key) from the pack
- [x] Column page + archive; backfilled for completed 2026 rounds
- [x] Runs after round finalisation

## 8. Scout's dossier ("really in depth")
For every draftee (and young player): recent news on his role, his club's
depth chart and ages at his position, a "path to games" rating, junior record.
Tonight's manual work, built in (it would have flagged Gale and Steed).
- [x] Club depth chart by position: who holds it (CBA, games), ages, contracts of time
- [x] Path to games rating, explained
- [x] News and quotes (web search through the model), cited, cached
- [x] On the player card / draft room

## 9. Trade advisor ("really cool")
"pitches good opportunities depending on where that team sits, analysis of
their strengths, weaknesses, are they built for the now or for the future?
... produce a bunch of suggested trades... and then as you click no, yes,
etc. it tunes the trades even more"
- [x] Club profile for every team: strengths, weaknesses by line, window (now v future)
- [x] Trade generator: deals that suit both clubs' windows and needs
- [x] Yes / no on each suggestion tunes the next ones (learned preferences, saved)
- [x] Hand off to the trade builder

## 18. Coach achievements
Badges for coaches, not players ("Fleeced", "Late bloomer", "Mr Loyal" ...).
"also needs a home to view this as a whole"
- [x] Achievement engine over the full history (backdated)
- [x] A home page for them: every coach, every badge, progress

## 21. Coach IQ
Points left on the bench each round against the best possible side.
"needs to be backdated to see where things are at the moment, maybe an
overall score that adjusts each week"
- [x] Best possible side per round (positions, flex, captain rules as scored)
- [x] Every completed round backdated
- [x] Overall IQ that moves each week + history chart
- [x] Updates on round finalisation

## Order
21 and 18 (pure history), 9, 8, 6, 1.

## Done (2026-12-01, all live)
- 21 Coach IQ and 18 achievements: League > Coaches (commit "League > Coaches").
- 9 Trade advisor: My Team > Advisor.
- 8 Scout's dossier: on the player card; news for every young player fetched on prod.
- 6 The Column: League > Column, every 2026 round backfilled.
- 1 Win probability: matchup page; 2026 replayed, live snapshots from 2027.
