# Onboard frame index

Find the same corner on two recordings even when their cameras start at different times and run at different frame rates. The index aligns each car to its own corner entry. All included markers and telemetry are synthetic.

## Which frame shows the first brake reading?

On the synthetic variable-rate capture, car A's first positive brake sample at entry lands on **frame 8**. Assuming a constant 25 fps would select **frame 12**, which starts 100 ms later. Car B has a valid speed reading but no usable image at entry.

Run this offline with Python 3.10+ from a checkout. The [public telemetry demo](https://yuki-motorsport-lab.vercel.app/) shows the separate replay data. This review runs locally.

```sh
mkdir -p local-data
python onboard.py synthetic-vfr.json 1 T3 A B --before 500 --after 100 --telemetry car-a.csv car-b.csv --review local-data/corner.html
```

Open `local-data/corner.html` and choose **First brake** for B. Frame 12 is available at −100 ms. Return to **Corner entry**. B's camera held that image for 200 ms. Under the example's 80 ms freshness limit it expires at −40 ms and the next image arrives at +80 ms. The paired export is blocked even though the 100 ms old telemetry still meets its separate 250 ms limit. The report embeds measurements and frame numbers only. Use a fresh output name for each review.

| 25 Hz output grid | Matching frame | Different frame | Estimate during a gap |
| --- | ---: | ---: | ---: |
| A | 11 | 17 | 0 |
| B | 6 | 19 | 3 |

The baseline distributes each camera's frames evenly across its own full duration and retains declared blank frames. The reference uses the [invented presentation times](synthetic-vfr.json) and hold limit. Counts cover 28 instants per car from −500 through +580 ms. Extra stops for entry, the query cursor and braking are excluded from counts unless they coincide with that grid. A short-lived image can fall between output frames. The review flags this separately from an unavailable image. The strips sample at 25 Hz, while the export checks **every interval**, including gaps between samples.

## Constant-rate reference

![Car A enters on frame 12. Car B enters on frame 18 with a positive brake sample 100 ms earlier.](entry.svg)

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

Start with [synthetic.json](synthetic.json) and use a separate index for each session. Give each camera its frame count and either a rational frame rate such as `"30000/1001"` plus `start_ms`, or two `[frame, session_ms]` anchors. Anchors fit a linear clock, including offset and constant drift. Use constant-rate recordings with frame zero at the start of the decoded stream. For variable rates use the timestamp index below. Split recordings at clock resets.

- Each car, lap and corner combination has one entry and exit in session milliseconds. The common window ends at the shorter corner duration plus the chosen post-roll. Negative cursor offsets require enough pre-roll.
- Frame numbers are zero-based. Ranges include the first frame and exclude the end. A frame covers the interval up to the next frame. The index uses exact rational arithmetic and reports millisecond offsets relative to entry.
- Use sorted `unavailable` ranges for corrupt or blank frames that still occupy positions in the video. The index also detects windows extending beyond either recording. `common` lists continuous shared spans and their source frame ranges.
- Supply [replay CSVs](https://github.com/YukiShinobi/Live-telemetry-system) in car order, with elapsed seconds on each car's marker clock. The latest sample must be on the same lap, in the window, at or before the cursor and at most `--max-age` milliseconds old (default 250). Otherwise the reading is null.

### Compare two laps on one camera

```sh
python onboard.py synthetic.json 1 T3 A A --second-lap 2 --telemetry car-a.csv car-a.csv
```

The two views are labelled `A@1` and `A@2`. Entry falls on frames 12 and 62. Supply both paths even when they refer to one recording. Each view uses only its requested lap. Omitting `--second-lap` preserves the two-car interface and JSON keys.

### Read variable frame times from MP4

Copy [alignment.json](alignment.json) and replace the example markers and alignments with your own. Use trusted self-contained local files you have permission to process. FFprobe and FFmpeg 6 or newer are recommended.

```sh
python probe.py alignment.json --camera A local-data/A.mp4 --camera B local-data/B.mp4 --max-hold-ms 80 --output local-data/index.json
python onboard.py local-data/index.json 1 T3 A B --before 500 --review local-data/checked.html
```

- [probe.py](probe.py) reads the first video stream in presentation order. One integer timestamp (`pts`) per frame, the rational seconds per tick (`time_base`) and the exclusive `end_pts` come from FFprobe. Missing or non-increasing timestamps, absent final duration and more than a million frames per stream fail closed. Sorting would silently change frame identity.
- [clockmap.py](clockmap.py) aligns the first image to `start_ms`, even for nonzero initial PTS. Alternatively, supply two anchors to fit session milliseconds per **tick**. A difference over 5% from the stream clock is rejected as a likely alignment error. This guard and the hold limit are modelling choices. Verify both against the source. Presentation time cannot establish camera exposure time.
- Binary search selects the last image starting at or before the cursor. Each image expires at the earlier of its next boundary and `max_hold_ms` after presentation. Declared holes also remove coverage. The report uses `clock="pts"` and a null `effective_fps` for these tracks.
- Probed indexes include SHA-256 of each MP4. The renderer checks file identity before decoding and file metadata again before publishing. This catches swapped or changed files, but cannot authenticate a user-edited index or correct bad markers. Hand-written examples have no file fingerprint.

## Export a paired clip locally

Rendering needs FFmpeg with libx264 and a destination filesystem supporting hard links. The optional integration test creates two short grey ramps, renders them and checks every paired frame. With FFmpeg absent the test is skipped.

```sh
python onboard.py local-data/index.json 1 T3 A B --before 500 --video local-data/A.mp4 local-data/B.mp4 --output local-data/pair.mp4
```

Replace the example markers with those for your files. Use two permitted, self-contained local MP4s in car order. Only use footage you may edit. Keep sources and outputs private in `local-data/`. No footage is included or downloaded.

The silent output stacks the first car above the second, each in a 640 × 360 panel. Every 40 ms the renderer selects the frame covering that instant in each recording. The final frame can extend less than 40 ms beyond the window. It refuses gaps, clips over 60 seconds, premature ends and existing destinations. Accurate frame selection decodes from the beginning, so long recordings may take time.


## Evidence and interview walkthrough

Run `python -m unittest -v`. The 30 tests include an independent interval comparison at 81,000 positions on 200 seeded clocks. With FFmpeg and FFprobe installed, two video tests generate brightness ramps and verify both decoded panels at all 30 constant-rate and 28 variable-rate output instants. The suite also checks a one-millisecond gap between output frames, file swaps and stale samples. Without media tools the corresponding tests skip.

Run `python check_replay.py ../Live-telemetry-system` with [this replay revision](https://github.com/YukiShinobi/Live-telemetry-system/tree/b12b3c4cdac4212894ef40b85a14eae5e48d1684) checked out separately. Its generated CSV supplies both laps. Invented camera times put the 91.0 and 98.9 km/h readings on frames 424 and 1950. [CI](.github/workflows/onboard.yml) also exercises the generated report with an offline browser.

This is an AI-assisted student project using synthetic inputs. For an interview, trace A's 500 ms sample through the interval [480, 540) ms. Explain how 30 frames over 1.2 seconds can average 25 fps while frame 12 starts at 600 ms. Then show why a valid pedal reading alone cannot justify exporting B's picture.
