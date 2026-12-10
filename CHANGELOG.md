# What changed

## v0.1.33

- Honor Pause and Cancel at the moment an imported game would be saved, and resume from the last committed record.
- Skip remote games with conflicting result markers and recognize single-board broadcast links stored in the PGN Site tag.
- Export FEN, JSON, and puzzle positions when saved engine lines are unavailable.

## v0.1.32

- Speed up browsing in the Library’s Recently added order, stepping through long games, and checking variation membership during annotated PGN export.
- Preserve exact time-control selections when a broadcast changes how the time control is displayed.
- Use the PGN’s complete game date when the UTC date is missing or partial, and recover from corrupt complete download fragments in the same attempt.
- Keep a Stockfish build available when a pending Shorts prediction can still queue a verification search.

## v0.1.31

- Save Shorts positions to an ordered shortlist with notes and To review, Ready, or Published status.
- Compare positions where Carlsen, Fischer, Tal, or Kasparov faced the same board and chose different moves.
- Reuse Stockfish’s runner-up score when it is also Maia’s favorite to avoid a redundant search.

## v0.1.30

- Three plausible moves requires two alternatives with at least 20% Maia 2600 probability each, including Maia’s favorite. The favorite must outrank Stockfish’s best move in Maia probability.

## v0.1.29

- Added filters in Shorts Ideas for only moves that save the game, tempting mistakes, three plausible moves, and best moves that Maia rates as rarer at 2600 than at 1600.
- Show the moves and estimates behind each match and open the position before the move.

## v0.1.28

- Added an optional shorts search for clear Stockfish best moves with a Maia 2600 probability below 1%.
- Browse matches in the Library and open the position before the move.

## v0.1.27

- Pieces follow the cursor while being dragged, and return to their original squares when a drag is canceled.

## v0.1.26

- Rebuilt the Windows application using the version 22 packaging configuration, including all features through version 25.

## v0.1.25

- Rebuilt the Windows and Python downloads with v0.1.25 in their filenames and extracted folders.

## v0.1.24

- Added monthly Lichess broadcast archives as a source for analyzing finished tournament games across multiple events.
- Preserved broadcast time-control text as published and kept recorded clocks and links to the original games.

## v0.1.23

- Scan finished games from a public Lichess tournament broadcast, a single round, or one board.
- Filter and review broadcast games by the published FIDE time category and retain available ratings, clocks, and links to the original broadcast.

## v0.1.22

- Renamed the app to Second Look Chess and added the version to its window title.
- Put the version in the Windows and Python download filenames and extracted folders.

## v0.1.21

- Move the game navigation buttons above the Analysis board, away from the moment controls below.

## v0.1.20

- Open the previous or next game from Analysis using the Library’s current Games filters and sort order. Navigation leaves each game’s Done status as it was.

## v0.1.19

- Give the evaluation bar a slimmer two-tone design with a midpoint tick and put the score next to the side with the advantage.

## v0.1.18

- The Games table shows **New**, **In progress**, **Fully viewed**, or **Done**. Fully viewed requires visiting every main-game position.
- Check **Done** in the Games table to finish a review early. Clearing the check shows the saved viewing progress again.

## v0.1.17

- Show move annotations in the upper-right corner of the destination square by default. Turn badges off under **View → Show move annotations on board** while keeping them in the game score.
- Display imported PGN annotations such as `!!`, `??`, and `!?` in the game score and on the board.

## v0.1.16

- Speed up Library pages by loading summaries and using saved positions for move notation. Preserve selected games and findings when results refresh.
- Reduce repeated work in Analysis, Scanner progress, archive date filtering, and idle queue polling.
- Count a missed reply only when the preceding finding records one. Look up occurrences for the position currently on the board, including variations.
- Recheck retained Stockfish workers when their executable or network files change on disk.

## v0.1.15

- Redesigned the app icon with a coral magnifier and chess squares for the toolbar, window, and Windows executable.
- Added a first-launch guide, Help → Quick start, and tooltips throughout Scanner, Library, Analysis, and engine setup.

## v0.1.13

- Filter single-day scans and date batches by a UTC game-start window with minute precision.

## v0.1.12

- See the saved scan decision for a move, including the depth, loss threshold, and reason a candidate was rejected.
- Batch several UTC days with independent game quotas and per-day progress in a single pass through each selected month.
- Group discoveries by position and played move, then open the source games to see their own Maia predictions.
- Review a filtered list across games and mark each finding or game reviewed from the analysis board.
- Open setup and storage from the toolbar or first launch. See readiness, disk use, and the scans that need an engine build.

## v0.1.11

- Smaller Analysis windows keep the board large and put Stockfish, the game score, findings, and the graph in side tabs.
- Compare any move with Stockfish, including moves the scan skipped. See the best and played moves from the same position, the resulting position, and the depth and source of each evaluation.
- Scanner labels source intake separately from Stockfish and Maia progress. Single-day mode shows one UTC date picker.
- Library shows readable time controls and lets you pick from the controls already in your games.
- The Lichess link opens the selected move, and Live Stockfish resumes when you return to Analysis.

## v0.1.10

- Scroll over the main board to step forward or backward through the game or current variation.
- Filter Games and Discoveries in the Library by time category or exact time control.

## v0.1.9

- Refined the interface with slate panels, teal controls, lavender Maia values and a more compact toolbar inspired by Nocturne.
- The game score pairs White and Black on a single row, with separate clickable moves and evaluations. The analysis panel shows the current evaluation beside the position controls.

## v0.1.8

- Toggle Live Stockfish on the Analysis tab to evaluate the current board and explore engine variations.
- Live analysis shares the existing Stockfish worker limit and leaves saved scanner results intact.

## v0.1.7

- Mistake detection starts at move 1 by default for new scans and reanalysis.

## v0.1.6

- Windows and Python ZIPs extract into versioned folders.
- The board uses Nocturne’s default Classic squares and Nibbler (shaded Merida) pieces. Recorded player clocks appear at the board edges.
- Hovering an engine continuation opens a separate miniature board. Scroll to move forward or backward through the variation.
- Scanner shows the actual Maia checkpoint path, can open its folder, and separates waiting jobs from active inference.

## v0.1.5

- Maia setup installs the missing CPU runtime in the Python edition and verifies a local prediction before reporting success.
- Remove the active Stockfish installation when it has no unfinished Stockfish work, while keeping saved analysis.
- Pick a single UTC day for an archive scan and use a managed cache limit as low as 1 GB. Streaming remains available for larger monthly files.

## v0.1.4

- Added a Python source download and launcher for systems that block the packaged executable.
- The launcher installs the core app first. Stockfish and Maia can be configured separately.
- Windows CI tests the extracted Python download before publishing it.

## v0.1.3

- Reanalyze a saved game directly with the currently selected Stockfish engine and retain both results.
- Saved scans retain their configured Stockfish worker limit alongside the global cap.
- Live integration tests now cover exports by game ID as well as game URL and username.

## v0.1.2

- The Windows download includes the Maia 3 CPU runtime. Download the verified model once from Scanner to enable predictions.
- The release workflow runs an actual Maia inference check from the packaged Windows executable before publication.

## v0.1.1

- Stream monthly Lichess archives, use public game exports, or import local PGN files.
- Discover mistakes with adaptive Stockfish searches and verify them at depth 20 with MultiPV 5.
- Review full games, evaluation graphs, engine lines, and missed punishments.
- Rank verified mistakes by Maia 3 move probability when the optional runtime and checkpoint are installed.
- Install official Stockfish development builds, keep older engine revisions, and resume interrupted scans.
- Export annotated PGN, FEN, CSV, JSON, and puzzle solutions.

The portable ZIP includes the scanner and Stockfish manager. For Maia, use the Windows source setup with the optional CPU runtime.
