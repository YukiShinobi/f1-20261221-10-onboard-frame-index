> **Portfolio review — 28 December 2026:** The review uses presentation timestamps instead of uniform frame-rate assumptions: entry is frame 8 rather than estimated frame 12, and another camera shows a stale image despite fresh telemetry. The 56 synthetic camera observations include 36 changed frame choices. Implementation review: [#1](https://github.com/YukiShinobi/f1-20261221-10-onboard-frame-index/pull/1). GitHub Actions passed for the reviewed heads at the time of this documentation update. Review changes are not part of the default branch until integrated.

# Onboard frame index

Find the same corner on two recordings even when their cameras start at different times and run at different frame rates. The index aligns each car to its own corner entry. All included markers and telemetry are synthetic.

![Car A enters on frame 12. Car B enters on frame 18 with a positive brake sample 100 ms earlier.](entry.svg)

## Find the samples

Run with Python 3.10+ from this directory. The index and telemetry lookup use only the standard library.

```sh
python onboard.py synthetic.json 1 T3 A B --before 500 --after 200 --telemetry car-a.csv car-b.csv
python onboard.py synthetic.json 2 T3 A B --at 200
python -m unittest -v
```

The first query covers 500 ms before entry through 700 ms after it. The second query puts the cursor inside B's missing video. Only the first 100 ms and the last 500 ms of that 800 ms corner can be compared.

| Lap 1 at entry | A | B |
| --- | ---: | ---: |
| Camera frame | 12 | 18 |
| Most recent speed | 162 km/h | 158 km/h |
| Age of reading | 0 ms | 100 ms |
| First positive brake sample in the window | 0 ms | −100 ms |

The samples establish when braking was **observed**. They cannot establish the exact moment either driver pressed the pedal.

## Index your recordings

Start with [synthetic.json](synthetic.json) and use a separate index for each session. Give each camera its frame count and either a rational frame rate such as `"30000/1001"` plus `start_ms`, or two `[frame, session_ms]` anchors. Anchors fit a linear clock, including offset and constant drift. Use constant-rate recordings with frame zero at the start of the decoded stream. Variable-rate footage and camera clock resets need preprocessing.

- Each car, lap and corner combination has one entry and exit in session milliseconds. The common window ends at the shorter corner duration plus the chosen post-roll. Negative cursor offsets require enough pre-roll.
- Frame numbers are zero-based. Ranges include the first frame and exclude the end. A frame covers the interval up to the next frame. The index uses exact rational arithmetic and reports millisecond offsets relative to entry.
- Use sorted `unavailable` ranges for corrupt or blank frames that still occupy positions in the video. The index also detects windows extending beyond either recording. `common` lists continuous shared spans and their source frame ranges.
- Supply [replay CSVs](https://github.com/YukiShinobi/Live-telemetry-system) in car order, with elapsed seconds on each car's marker clock. The latest sample must be on the same lap, in the window, at or before the cursor and at most `--max-age` milliseconds old (default 250). Otherwise the reading is null. [Try the portfolio telemetry demo](https://yuki-motorsport-lab.vercel.app/).

## Export a paired clip locally

Rendering needs FFmpeg with libx264 and a destination filesystem supporting hard links. The optional integration test creates two short grey ramps, renders them and checks every paired frame. With FFmpeg absent the test is skipped.

```sh
python onboard.py synthetic.json 1 T3 A B --before 500 --after 200 --video local-data/A.mp4 local-data/B.mp4 --output local-data/pair.mp4
```

Replace the example markers with those for your files. Use two permitted, self-contained local MP4s in car order. Only use footage you may edit. Keep sources and outputs private in `local-data/`. No footage is included or downloaded.

The silent output stacks the first car above the second, each in a 640 × 360 panel. Every 40 ms the renderer selects the frame covering that instant in each recording. The final frame can extend less than 40 ms beyond the window. It refuses gaps, clips over 60 seconds, premature ends and existing destinations. Accurate frame selection decodes from the beginning, so long recordings may take time.
