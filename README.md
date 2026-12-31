# kids_projector_toolkit

A single-file, dependency-free Python toolkit for the SNWIDA Story Projector for Kids, which
plays videos in a very specific AVI format.

- **`encode`** — transcode ordinary videos (MP4, MKV, MOV, …) into the exact
  format the projector expects, with device-style `MOVnnnnn.avi` file names.
- **`thumbnail`** — repair "black" menu thumbnails and draw the file name onto
  the first frame so clips can be told apart on the projector.
- **`decode`** — recover readable copies of recordings made *by* the device,
  which store an obfuscated payload.
- **`info`** — inspect a file: container structure, chunk counts, and whether
  the payload is plaintext or obfuscated.

Everything lives in one script, `kids_projector_toolkit.py`: standard library
only. The projector's substitution table is embedded in the script as
the `TABLE_HEX` constant.

## Table of contents

- [Requirements](#requirements)
- [Installation](#installation)
- [Quick start](#quick-start)
- [The target format](#the-target-format)
- [Commands](#commands)
  - [encode](#encode)
  - [decode](#decode)
  - [thumbnail](#thumbnail)
  - [info](#info)
- [Files it creates](#files-it-creates)
- [Exit status](#exit-status)
- [How the obfuscation works](#how-the-obfuscation-works)
- [Troubleshooting](#troubleshooting)
- [Notes and limitations](#notes-and-limitations)
- [License](#license)

## Requirements

| Requirement | Notes |
|---|---|
| Python 3.8+ | standard library only — nothing to `pip install` |
| `ffmpeg` | on `PATH`, or point at it with `--ffmpeg /path/to/ffmpeg` |
| `ffmpeg` built with `drawtext` | **required** for thumbnail labels (labels are on by default) |
| `ffprobe` | on `PATH`; used by `encode` to detect audio and by `info` |

`encode` and `thumbnail` check for `drawtext` before doing any work and **exit
with an error** if the ffmpeg build lacks it. Pass `--no-label` to either
command to run without labels — no `drawtext` is needed then.

Check your ffmpeg supports labels:

```bash
ffmpeg -hide_banner -filters | grep drawtext
```

If that prints a line, you're good. On Debian/Ubuntu the package `ffmpeg`
includes it.

## Installation

No installation step is needed — `kids_projector_toolkit.py` is self-contained.

```bash
git clone <repository-url>
cd kids_projector_toolkit
python3 kids_projector_toolkit.py --help
```

Optionally make it executable and drop the `python3` prefix:

```bash
chmod +x kids_projector_toolkit.py
./kids_projector_toolkit.py --help
```

## Quick start

```bash
# 1. Encode a folder of videos for the SD card
python3 kids_projector_toolkit.py encode ~/Videos/kids -o ./converted -r

# 2. Copy ./converted/MOV*.avi to the projector's SD card
#    (typically into the folder the projector uses for playback)

# 3. Decode a recording pulled off the device
python3 kids_projector_toolkit.py decode ./recording.avi -o ./readable

# 4. Inspect a file to see what it actually is
python3 kids_projector_toolkit.py info ./converted/MOV00001.avi
```

## The target format

`encode` always produces a file with these properties, because that is what
the projector accepts:

| Property | Value |
|---|---|
| Container | AVI (RIFF) |
| Video codec | MJPEG (`-q:v N`, pixel format `yuvj420p`) |
| Resolution | 720x480 |
| Frame rate | 20 fps |
| Sample aspect ratio | 8:9 |
| Audio codec | 32 kHz, mono, 16-bit PCM (`pcm_s16le`) |
| Audio channels | 1 |

Silent inputs are handled: audio flags are dropped automatically when the
source has no audio stream, so you don't need to pre-strip it yourself.

## Commands

| Command | Purpose |
|---|---|
| `encode PATH [PATH ...]` | transcode videos into device-ready AVIs |
| `thumbnail PATH [PATH ...]` | replace black first frames and label thumbnails |
| `decode PATH [PATH ...]` | reverse the recorder's obfuscation on device recordings |
| `info PATH [PATH ...]` | print container and stream facts |

Run `--help` on any command for the full flag list.

### encode

```bash
kids_projector_toolkit.py encode PATH [PATH ...] [-o DIR] [-r] [--no-card]
                         [--start N] [-f] [--stretch]
                         [--no-fix-thumbnail] [--no-label] [--label-card]
                         [-q N] [--thumb-skip S] [--thumb-window S]
                         [--black-threshold L] [--dry-run]
                         [--log NAME] [--ffmpeg PATH] [--debug-argv]
```

`PATH` can be files, directories, or a mix. Directories are scanned one level
deep by default, or recursively with `-r`.

| Option | Default | Meaning |
|---|---|---|
| `-o DIR` | `.` | output directory |
| `-r` | off | descend into subdirectories |
| `--no-card` | off | name outputs from the source stem instead of `MOVnnnnn.avi` |
| `--start N` | `1` | floor for the first `MOV` number |
| `-f`, `--force` | off | overwrite existing outputs |
| `--stretch` | off | stretch to fill 720x480 instead of letterboxing |
| `--no-fix-thumbnail` | off | leave an all-black first frame alone |
| `--no-label` | off | do not draw the file name on the thumbnail; also removes the `drawtext` requirement |
| `--label-card` | off | label with `MOVnnnnn` instead of the source name |
| `-q N` | `4` | MJPEG quality (lower number = better quality, bigger files) |
| `--thumb-skip S` | `8` | seconds in before looking for a usable first frame |
| `--thumb-window S` | `10` | how far past `--thumb-skip` to keep looking |
| `--black-threshold L` | `16` | mean luma (0–255) under which frame 0 counts as black |
| `--dry-run` | off | print the plan, encode nothing |
| `--log NAME` | `kids_projector_toolkit.log` | log file inside the output directory |
| `--ffmpeg PATH` | `ffmpeg` | alternate ffmpeg binary |
| `--debug-argv` | off | print each ffmpeg command line before running it |

#### Batch numbering and the manifest

When encoding a folder, outputs are numbered sequentially as
`MOV00001.avi`, `MOV00002.avi`, … and a ledger is written to
`.kids_projector_toolkit_export.tsv` in the output directory:

```
/absolute/path/to/Lego Cement Mixer.mp4	MOV00001.avi
```

Each re-run consults this ledger and **skips sources that already have an
output**. That keeps re-runs idempotent: you never re-encode finished files,
never renumber existing files, and never accumulate duplicates. If you delete
a ledger, the next run starts numbering from `--start` and will re-export
everything.

#### Examples

```bash
# encode a single file into the current directory
python3 kids_projector_toolkit.py encode "clip.mp4"

# encode a whole folder tree into ./converted
python3 kids_projector_toolkit.py encode ~/Videos/kids -o ./converted -r

# preview what would happen without encoding anything
python3 kids_projector_toolkit.py encode ~/Videos/kids -o ./converted -r --dry-run

# force a re-encode of everything, without touching thumbnails
python3 kids_projector_toolkit.py encode ~/Videos/kids -o ./converted -r -f --no-label
```

### decode

```bash
kids_projector_toolkit.py decode PATH [PATH ...] [-o DIR] [-r] [-f] [--dry-run]
```

Device recordings store their video and audio payloads as bytes translated
through a 256-byte substitution table. `decode` applies the inverse for every
`00dc` (video) and `01wb` (audio) chunk, leaves the first video frame as it is,
and verifies JPEG start/end markers on every frame before saving. The result is
written as `NAME.decoded.avi` beside the input, or into `-o DIR`.

| Option | Default | Meaning |
|---|---|---|
| `-o DIR` | beside input | where `.decoded.avi` is written |
| `-r` | off | descend into subdirectories |
| `-f`, `--force` | off | decode even if the payload already looks like plaintext |
| `--dry-run` | off | list what would be decoded |

```bash
python3 kids_projector_toolkit.py decode ./recording.avi -o ./readable
python3 kids_projector_toolkit.py decode /media/card -r -o ./readable
```

### thumbnail

```bash
kids_projector_toolkit.py thumbnail PATH [PATH ...] [-r]
                         [--thumb-skip S] [--thumb-window S]
                         [--black-threshold L] [--no-label] [--label-card]
                         [-q N] [--dry-run] [--ffmpeg PATH]
```

The projector's file browser displays **frame 0** of each file. Two problems
follow from that:

1. Clips that fade in from black look like empty entries in the menu.
2. Similar clips are impossible to tell apart.

`thumbnail` fixes both, touching frame 0 only:

- If frame 0's mean luma is below `--black-threshold`, the JPEG of the first
  usable frame at or after `--thumb-skip` seconds is copied into the first
  video chunk. Nothing is re-encoded, the duration is unchanged, and audio is
  untouched.
- The file name is then drawn along the bottom of the frame with ffmpeg's
  `drawtext`: white text, black outline, semi-dark box, 28 px, bottom-left,
  truncated to 40 characters with `...`.

Because the first frame's JPEG is re-encoded, the `movi` list and `idx1` index
are rebuilt. The frame count is unchanged, so no duration or stream headers are
touched.

| Option | Default | Meaning |
|---|---|---|
| `-r` | off | descend into subdirectories |
| `--thumb-skip S` | `8` | seconds in before looking for a usable frame |
| `--thumb-window S` | `10` | how far past `--thumb-skip` to keep looking |
| `--black-threshold L` | `16` | mean luma (0–255) under which frame 0 is black |
| `--no-label` | off | do not draw the file name; removes the `drawtext` requirement |
| `--label-card` | off | label with `MOVnnnnn` instead of the source name |
| `-q N` | `4` | MJPEG quality of the re-encoded label frame (lower is better) |
| `--dry-run` | off | report what would change |
| `--ffmpeg PATH` | `ffmpeg` | alternate ffmpeg binary |

#### Where the label text comes from

1. With `--label-card`: the exported card name, e.g. `MOV00003`.
2. Otherwise the source file's stem, looked up in
   `.kids_projector_toolkit_export.tsv`.
3. If the file is not in the manifest, the exported file's own name is used.

```bash
# preview the repairs on a folder you already exported
python3 kids_projector_toolkit.py thumbnail ./converted -r --dry-run

# apply them in place
python3 kids_projector_toolkit.py thumbnail ./converted -r
```

If a fade-in is still missed, raise the threshold, e.g.
`--black-threshold 24`. A genuinely dark scene rarely averages under 24/255.

> **Caveat:** frame index N is treated as N / 20 seconds. That holds for files
> this toolkit produced (fixed 20 fps) but not for arbitrary variable-frame-rate
> AVIs. Only run `thumbnail` on your own output.

### info

```bash
kids_projector_toolkit.py info PATH [PATH ...]
```

Prints the RIFF chunk tree (descending into the `hdrl`/`strl` lists),
per-stream chunk counts (including zero-size chunks), whether the payload looks
obfuscated or plaintext, and ffprobe's stream list. Useful when a file won't
play and you want to know whether the problem is the container, the payload, or
the streams.

## Files it creates

| File | Where | Purpose |
|---|---|---|
| `MOVnnnnn.avi` | output directory | device-ready video |
| `NAME.decoded.avi` | `-o` or beside input | readable copy of a device recording |
| `.kids_projector_toolkit_export.tsv` | output directory | source → number ledger; keeps re-runs stable and supplies thumbnail labels |
| `kids_projector_toolkit.log` | output directory | appended log of each encode run (`--log NAME` to change) |

The manifest and log are plain text. The manifest is appended line by line as
files succeed, so even an interrupted batch leaves a correct partial ledger.

Temporary work files (staged encodes, label text and JPEG files) are created in
the system temp directory and always removed, whether the run succeeds or not.

## Exit status

| Code | Meaning |
|---|---|
| `0` | everything succeeded |
| `1` | at least one input failed, or a precondition failed (no inputs found, ffmpeg lacks `drawtext`, input path missing) |
| `2` | command line could not be parsed (from `argparse`) |

## How the obfuscation works

Device recordings replace every payload byte with `TABLE[byte]`, where `TABLE`
is a 256-byte substitution table embedded in the script as `TABLE_HEX`.
`decode` applies the inverse; the first video frame is kept as-is. `encode`
never obscures anything — the projector plays plaintext AVI files perfectly, so
standard ffmpeg output is all it needs.

`info` reports whether a given file's payload looks obfuscated or plaintext, so
you can tell at a glance which treatment a file needs.

## Troubleshooting

If files appear in the menu but both thumbnails and playback are blank on
**XNO-P202-M1-260B13** firmware, see the [tested FFmpeg compatibility recipe](docs/xno-p202-m1-260b13.md).

| Symptom | Likely cause | Fix |
|---|---|---|
| `error: 'ffmpeg' cannot draw thumbnail labels: no 'drawtext' filter` | ffmpeg was built without `drawtext` | install an ffmpeg build with libfreetype, point `--ffmpeg` at one, or pass `--no-label` |
| File shows as a black/blank tile in the menu | frame 0 is black | `thumbnail --thumb-skip 8` (or raise `--black-threshold`) |
| `decode` reports plaintext already | file was never obfuscated | nothing to do; pass `-f` to force it anyway |
| Re-running batch makes duplicates | ledger deleted or output directory changed | keep `.kids_projector_toolkit_export.tsv` with the AVIs, or use `--no-card` naming |
| Audio out of sync after manual editing | rewriting AVIs by hand | don't hand-edit; use the `thumbnail` command, which preserves timing |
| Output file bigger than expected | MJPEG quality | raise `-q` (e.g. `-q 6`) for smaller files |
| `label: failed (…)` after an encode | label step could not touch the first frame | run `info` on the file; check `--debug-argv` for the ffmpeg invocation |

## Notes and limitations

- The toolkit is opinionated about the target format on purpose. If the
  projector ever accepts a different resolution or frame rate, the constants at
  the top of the script are the place to change them.
- `thumbnail` and `encode` modify AVIs by rebuilding the `movi` list and
  `idx1`; they assume a well-formed RIFF/AVI that this toolkit or ffmpeg wrote.
- Thumbnail labels are painted into the first JPEG, so during playback you also
  see the label for one frame (about 50 ms at 20 fps). Use `--no-label` if that
  flash bothers you.
- Cross-device moves are handled: if `os.replace` fails with `EXDEV`, the file
  is copied and removed instead.
- Labels are burned with a system font (DejaVu Sans or similar). If no usable
  font exists, the label step reports an error and the video itself is kept.

## License

Released under the [MIT License](LICENSE).

```
MIT License

Copyright (c) 2026 Nicholas Jeppson 
```

See the [`LICENSE`](LICENSE) file for the full text.

