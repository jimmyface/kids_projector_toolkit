#!/usr/bin/env python3
"""kids_projector_toolkit - encode, repair and inspect AVI files for the SNWIDA Story Projector for Kids
video projector that plays MJPEG/AVI files in a very spcific format.

Commands
--------
encode     transcode ordinary videos into the device's AVI format
thumbnail  replace black first frames and draw the file name on frame 0
decode     recover plain copies of recordings made by the device
info       print container and stream facts about a file

Standard library only; ``ffmpeg`` and ``ffprobe`` must be on PATH (or pass
``--ffmpeg``).  Drawing thumbnail labels additionally requires an ffmpeg build
with the ``drawtext`` filter.  Run ``kids_projector_toolkit.py <command> --help``
or see README.md for the full documentation.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

# Target format the projector accepts.
WIDTH, HEIGHT, FPS, SAR = 720, 480, 20, "8/9"
AUDIO_RATE, AUDIO_CH, MJPEG_Q = 32000, 1, 4

VIDEO_EXT = {".mp4", ".mkv", ".mov", ".m4v", ".webm", ".avi",
             ".mpg", ".mpeg", ".ts"}
SKIP_SUFFIX = (".plain.avi", ".ffmpeg.avi", ".decoded.avi")
MANIFEST = ".kids_projector_toolkit_export.tsv"
LABEL_MAX = 40                      # characters drawn on a thumbnail label

# 256-byte payload substitution table (cipher -> plaintext) used by the device.
TABLE_HEX = "cefd0e82cc156308f5a2f4911749c9b938ffbc9ded0f8127c668a79eba3e845c3dc4b3e019578b1f3a4bdf32283cf735fa7f8ddecdac5661c7ea2c4f14665aa61eb4f05f70d3f8cfb0e7016e6ae9ab83368edac2d696d06729aad14ce126d8d534063bcaeb2be68c1d5085bb945bbff67542547eaf4da3b5dd5eefa4fe98a1f3f2467d45c5316976809b474e6d7c52c133d2e2558f488aeed711ae077b62a559cb640c41ec0b9c512089b11b65c8b7b21073443743bd6b3fa0991a9290409a020d18c01c22127af12ee42a536fe3792df9b8863978d9a9770358fb7416dc97b6952f21309f72002524710993ad4abe60d4050a88c3fce523a85d138704e8db6c"


# ---------------------------------------------------------------------------
# substitution table
# ---------------------------------------------------------------------------

def decrypt_table():
    """Return the 256-byte cipher -> plaintext table from TABLE_HEX."""
    if not TABLE_HEX:
        sys.exit("TABLE_HEX is empty - restore the constant in "
                 "kids_projector_toolkit.py")
    dec = bytes.fromhex(TABLE_HEX)
    if len(dec) != 256 or sorted(dec) != list(range(256)):
        sys.exit("TABLE_HEX is not a 256-byte permutation")
    return dec


# ---------------------------------------------------------------------------
# AVI plumbing (read-only inspection, plus payload translation)
# ---------------------------------------------------------------------------

def _riff_total(buf):
    """Total useful byte length of a RIFF/AVI buffer, or None if not AVI."""
    if len(buf) < 12 or buf[:4] != b"RIFF" or buf[8:12] != b"AVI ":
        return None
    return min(len(buf), 8 + struct.unpack_from("<I", buf, 4)[0])


def iter_chunks(buf, start, end):
    """Yield (fourcc, payload_offset, payload_size) for a chunk list."""
    p = start
    while p + 8 <= end:
        fourcc = buf[p:p + 4]
        size = struct.unpack_from("<I", buf, p + 4)[0]
        if p + 8 + size > end:
            return
        yield fourcc, p + 8, size
        p += 8 + size + (size & 1)


def movi_span(buf):
    """Return (payload_start, payload_end) of the movi list, or None."""
    total = _riff_total(buf)
    if total is None:
        return None
    for fourcc, off, size in iter_chunks(buf, 12, total):
        if fourcc == b"LIST" and buf[off:off + 4] == b"movi":
            return off + 4, off + size
    return None


def payload_chunks(buf):
    """Yield (fourcc, offset, size) for the chunks inside movi."""
    span = movi_span(buf)
    if span is None:
        return
    start, end = span
    yield from iter_chunks(buf, start, end)


def payload_is_scrambled(buf):
    """Heuristic: look at the second video frame. None if undecidable."""
    seen = 0
    for fourcc, off, size in payload_chunks(buf):
        if fourcc == b"00dc" and size:
            seen += 1
            if seen == 2:
                return buf[off:off + 2] != b"\xff\xd8"
    return None


def riff_tree(buf):
    """Chunk-tree lines (descending into hdrl/strl lists) for `info`."""
    total = _riff_total(buf)
    if total is None:
        return []
    lines = []

    def walk(start, end, depth):
        for fourcc, off, size in iter_chunks(buf, start, end):
            tag = ""
            if fourcc == b"LIST":
                tag = " " + buf[off:off + 4].decode("latin1", "replace")
            lines.append("%s%-6s %d%s" % ("  " * depth,
                                          fourcc.decode("latin1").strip(),
                                          size, tag))
            if fourcc == b"LIST" and buf[off:off + 4] in (b"hdrl", b"strl"):
                walk(off + 4, off + size, depth + 1)

    walk(12, total, 0)
    return lines


# ---------------------------------------------------------------------------
# encode
# ---------------------------------------------------------------------------

def have_audio(path):
    """True if `path` has an audio stream (ffprobe on PATH)."""
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=index", "-of", "csv=p=0", path],
        capture_output=True, text=True)
    return bool(r.stdout.strip())


def encode_one(src, dest, quality, stretch, ffmpeg="ffmpeg", debug=False):
    """Transcode one file with stock ffmpeg flags. Returns error or None."""
    vf = "fps=%d,setsar=%s" % (FPS, SAR)
    if stretch:
        vf = "scale=%d:%d,%s" % (WIDTH, HEIGHT, vf)
    else:
        vf = ("scale=%d:%d:force_original_aspect_ratio=decrease,"
              "pad=%d:%d:(ow-iw)/2:(oh-ih)/2,%s"
              % (WIDTH, HEIGHT, WIDTH, HEIGHT, vf))

    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", src,
           "-vf", vf, "-r", str(FPS),
           "-c:v", "mjpeg", "-q:v", str(quality), "-pix_fmt", "yuvj420p"]
    if have_audio(src):
        cmd += ["-c:a", "pcm_s16le", "-ar", str(AUDIO_RATE),
                "-ac", str(AUDIO_CH)]
    else:
        cmd += ["-an"]
    cmd += ["-f", "avi", dest]

    if debug:
        print("CMD:", " ".join(str(x) for x in cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return (r.stderr or r.stdout).strip()[-400:] or "ffmpeg failed"
    if not os.path.exists(dest) or os.path.getsize(dest) == 0:
        return "no output written"
    return None


# ---------------------------------------------------------------------------
# decode
# ---------------------------------------------------------------------------

def decode_one(src, dest, force=False):
    """Undo the recorder's payload obfuscation, writing a plain AVI."""
    dec = decrypt_table()
    with open(src, "rb") as fh:
        buf = bytearray(fh.read())
    if movi_span(buf) is None:
        return "not a RIFF/AVI with a movi list"
    if payload_is_scrambled(buf) is False and not force:
        return "payload already looks like plaintext (use --force to decode anyway)"

    first_video = True
    touched = 0
    for fourcc, off, size in payload_chunks(buf):
        if fourcc not in (b"00dc", b"01wb") or not size:
            continue
        if fourcc == b"00dc" and first_video:
            first_video = False        # the recorder leaves frame 0 in the clear
            continue
        buf[off:off + size] = buf[off:off + size].translate(dec)
        touched += 1
    if not touched:
        return "no payload chunks found"

    bad = seen = 0
    for fourcc, off, size in payload_chunks(buf):
        if fourcc == b"00dc" and size:
            seen += 1
            if (buf[off:off + 2] != b"\xff\xd8"
                    or buf[off + size - 2:off + size] != b"\xff\xd9"):
                bad += 1
    if seen and bad:
        return "decoded %d chunks but %d/%d video frames are not valid JPEG" % (
            touched, bad, seen)

    with open(dest, "wb") as fh:
        fh.write(buf)
    return None


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------

def find_inputs(paths, recursive):
    """Absolute paths of video files named by `paths`."""
    found = []
    for raw in paths:
        p = os.path.abspath(os.path.expanduser(raw))
        if os.path.isfile(p):
            found.append(p)
            continue
        if not os.path.isdir(p):
            sys.exit("not found: %s" % raw)
        if recursive:
            for dirpath, dirnames, names in os.walk(p):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                for n in sorted(names):
                    found.append(os.path.join(dirpath, n))
        else:
            for n in sorted(os.listdir(p)):
                q = os.path.join(p, n)
                if os.path.isfile(q):
                    found.append(q)
    out = []
    for p in found:
        low = p.lower()
        if low.endswith(SKIP_SUFFIX) or os.path.basename(p).startswith("."):
            continue
        if os.path.splitext(low)[1] in VIDEO_EXT:
            out.append(p)
    return out


def safe_name(path, used):
    """Collision-free output name derived from the source stem."""
    base = os.path.splitext(os.path.basename(path))[0]
    base = re.sub(r"[^A-Za-z0-9 ._-]+", "_", base).strip(" ._") or "video"
    name = base + ".avi"
    i = 2
    while name.lower() in used:
        name = "%s_%d.avi" % (base, i)
        i += 1
    used.add(name.lower())
    return name


def next_card_number(outdir, start):
    """First free MOVnnnnn number, never below `start`."""
    top = -1
    if os.path.isdir(outdir):
        for n in os.listdir(outdir):
            m = re.fullmatch(r"MOV(\d{5})\.avi", n, re.I)
            if m:
                top = max(top, int(m.group(1)))
    return max(top + 1, start)


def load_manifest(outdir):
    """Return ({source path: exported name}, manifest path)."""
    path = os.path.join(outdir, MANIFEST)
    mapping = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 2:
                    mapping[parts[0]] = parts[1]
    return mapping, path


def move_file(src, dest):
    """Move across filesystems if needed (os.replace fails with EXDEV)."""
    try:
        os.replace(src, dest)
    except OSError:
        shutil.move(src, dest)


# ---------------------------------------------------------------------------
# thumbnail repair
#   The projector's browser shows frame 0 of each file, so a video that
#   fades in from black looks like an empty entry.  If frame 0 is all black,
#   swap its JPEG payload for a later frame's: no re-encode, no change to
#   duration or audio, and the frame count stays identical.
# ---------------------------------------------------------------------------

def _split_movi(buf):
    """Return (prefix_before_movi, [(fourcc, payload)]) or (None, None)."""
    total = _riff_total(buf)
    if total is None:
        return None, None
    p = 12
    while p + 8 <= total:
        fourcc = buf[p:p + 4]
        size = struct.unpack_from("<I", buf, p + 4)[0]
        if fourcc == b"LIST" and buf[p + 8:p + 12] == b"movi":
            chunks, q = [], p + 12
            end = min(len(buf), p + 8 + size)
            while q + 8 <= end:
                fcc = buf[q:q + 4]
                sz = struct.unpack_from("<I", buf, q + 4)[0]
                if q + 8 + sz > end:
                    break
                chunks.append((fcc, buf[q + 8:q + 8 + sz]))
                q += 8 + sz + (sz & 1)
            return buf[:p], chunks
        p += 8 + size + (size & 1)
    return None, None


def _build_avi(prefix, chunks):
    """Rebuild a RIFF/AVI from a prefix and chunk list, with a fresh idx1."""
    body = b"".join(fcc + struct.pack("<I", len(pay)) + pay +
                    (b"\0" if len(pay) & 1 else b"")
                    for fcc, pay in chunks)
    movi = b"LIST" + struct.pack("<I", 4 + len(body)) + b"movi" + body
    hlen = len(prefix)
    idx, cur = bytearray(), hlen + 12
    for fcc, pay in chunks:
        idx += fcc + struct.pack("<III", 0x10, cur - hlen - 8, len(pay))
        cur += 8 + len(pay) + (len(pay) & 1)
    out = prefix + movi + b"idx1" + struct.pack("<I", len(idx)) + bytes(idx)
    return b"RIFF" + struct.pack("<I", len(out) - 8) + out[8:]


def _frame_lumas(path, count, ffmpeg="ffmpeg", size=(32, 24)):
    """Mean luma (0..255) of each of the first `count` frames."""
    w, h = size
    r = subprocess.run(
        [ffmpeg, "-v", "error", "-i", path, "-an", "-vf",
         "scale=%d:%d,format=gray" % (w, h), "-frames:v", str(max(1, count)),
         "-f", "rawvideo", "-"],
        capture_output=True)
    data = r.stdout or b""
    n = len(data) // (w * h)
    return [sum(data[i * w * h:(i + 1) * w * h]) / float(w * h)
            for i in range(n)]


def choose_thumbnail_frame(path, skip_seconds=8.0, window_seconds=10.0,
                           threshold=16.0, ffmpeg="ffmpeg"):
    """Frame index to promote to frame 0, or None if frame 0 is fine."""
    count = int((skip_seconds + window_seconds) * FPS) + 1
    lumas = _frame_lumas(path, count, ffmpeg=ffmpeg)
    if not lumas or lumas[0] >= threshold:
        return None
    start = min(int(skip_seconds * FPS), len(lumas) - 1)
    for i in range(start, len(lumas)):
        if lumas[i] >= threshold:
            return i
    if len(lumas) > start:
        return max(range(start, len(lumas)), key=lambda i: lumas[i])
    return None


def replace_first_frame(path, frame_index):
    """Copy the JPEG of `frame_index` into the first 00dc chunk, in place."""
    with open(path, "rb") as fh:
        buf = fh.read()
    prefix, chunks = _split_movi(buf)
    if not chunks:
        return "not an AVI with a movi list"
    vidx = [i for i, (fcc, _) in enumerate(chunks) if fcc == b"00dc"]
    if frame_index >= len(vidx):
        return "only %d video frames, cannot use frame %d" % (
            len(vidx), frame_index)
    chunks[vidx[0]] = (b"00dc", chunks[vidx[frame_index]][1])
    with open(path, "wb") as fh:
        fh.write(_build_avi(prefix, chunks))
    return None


# ---------------------------------------------------------------------------
# thumbnail label
#   Draw the file name along the bottom of frame 0 so the projector's menu
#   shows which clip is which.  Only that one JPEG is re-encoded.
# ---------------------------------------------------------------------------

_LABEL_FONTS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)
_drawtext_cache = {}


def _has_drawtext(ffmpeg="ffmpeg"):
    """True if `ffmpeg` provides the drawtext filter (cached per binary)."""
    if ffmpeg not in _drawtext_cache:
        try:
            r = subprocess.run([ffmpeg, "-hide_banner", "-filters"],
                               capture_output=True, text=True)
        except OSError:
            _drawtext_cache[ffmpeg] = False
        else:
            _drawtext_cache[ffmpeg] = bool(
                re.search(r"\bdrawtext\b", r.stdout or ""))
    return _drawtext_cache[ffmpeg]


def require_drawtext(ffmpeg="ffmpeg"):
    """Exit with a helpful message unless `ffmpeg` can draw text.

    Labels are drawn with ffmpeg's drawtext filter.  Without it the requested
    label workload cannot be done, so the run is refused up front instead of
    silently producing unlabelled thumbnails.
    """
    if _has_drawtext(ffmpeg):
        return
    sys.exit(
        "error: %r cannot draw thumbnail labels: no 'drawtext' filter.\n"
        "  Install an ffmpeg build with libfreetype (Debian/Ubuntu: "
        "apt install ffmpeg),\n"
        "  point --ffmpeg at such a build, or pass --no-label to skip labels."
        % ffmpeg)


def clean_label(text, limit=LABEL_MAX):
    """Collapse whitespace and truncate `text` to `limit` characters."""
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit - 3].rstrip() + "..."
    return text


def _label_filter(textfile, font):
    """drawtext filter that burns `textfile` onto the frame."""
    tf = textfile.replace("\\", "/")
    if font.endswith(".ttf"):
        which = "fontfile='%s'" % font.replace("\\", "/")
    else:
        which = "font='%s'" % font
    return ("drawtext=textfile='%s':%s:fontsize=28:fontcolor=white:"
            "borderw=2:bordercolor=black@0.85:box=1:boxcolor=black@0.5:"
            "boxborderw=10:x=16:y=h-text_h-16" % (tf, which))


def label_avi_frame(path, text, quality=MJPEG_Q, ffmpeg="ffmpeg"):
    """Burn `text` into the JPEG of the first 00dc chunk, re-encoding it with
    the same flags the encoder used (mjpeg / same q / yuvj420p) so the
    projector accepts it like any other frame.  Returns an error string or
    None."""
    text = clean_label(text)
    if not text:
        return "empty label"
    with open(path, "rb") as fh:
        buf = fh.read()
    prefix, chunks = _split_movi(buf)
    if not chunks:
        return "not an AVI with a movi list"
    vidx = [i for i, (fcc, _) in enumerate(chunks) if fcc == b"00dc"]
    if not vidx:
        return "no video chunks"
    if not chunks[vidx[0]][1]:
        return "first video frame is empty"

    d = tempfile.mkdtemp(prefix="kids-projector-lbl-")
    try:
        textfile = os.path.join(d, "label.txt")
        src_jpg = os.path.join(d, "in.jpg")
        out_jpg = os.path.join(d, "out.jpg")
        with open(textfile, "w", encoding="utf-8") as fh:
            fh.write(text)
        with open(src_jpg, "wb") as fh:
            fh.write(chunks[vidx[0]][1])

        done = False
        err = "no usable font for drawtext"
        for font in ("DejaVu Sans",) + _LABEL_FONTS:
            if font.endswith(".ttf") and not os.path.exists(font):
                continue
            if os.path.exists(out_jpg):
                os.unlink(out_jpg)
            cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                   "-f", "mjpeg", "-i", src_jpg,
                   "-vf", _label_filter(textfile, font),
                   "-frames:v", "1", "-c:v", "mjpeg", "-q:v", str(quality),
                   "-pix_fmt", "yuvj420p", "-f", "mjpeg", out_jpg]
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode == 0 and os.path.exists(out_jpg) \
                    and os.path.getsize(out_jpg) > 0:
                with open(out_jpg, "rb") as fh:
                    chunks[vidx[0]] = (b"00dc", fh.read())
                done = True
                break
            err = ((r.stderr or r.stdout or "ffmpeg failed").strip()[-200:]
                   or "ffmpeg failed")
            if "font" not in err.lower():
                break               # not a font problem: another font won't help
        if not done:
            return err
    finally:
        shutil.rmtree(d, ignore_errors=True)

    with open(path, "wb") as fh:
        fh.write(_build_avi(prefix, chunks))
    return None


def _manifest_names(outdir):
    """{exported name (lower): source path} used to resolve label text."""
    inv = {}
    path = os.path.join(outdir, MANIFEST)
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 2:
                    inv[parts[1].lower()] = parts[0]
    return inv


def label_text_for(args, path):
    """Card name with --label-card, else source stem, else exported stem."""
    if getattr(args, "label_card", False):
        return os.path.splitext(os.path.basename(path))[0]
    src = _manifest_names(os.path.dirname(path)).get(
        os.path.basename(path).lower())
    return os.path.splitext(os.path.basename(src or path))[0]


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_encode(args):
    inputs = find_inputs(args.paths, args.recursive)
    if not inputs:
        sys.exit("no video files found")
    if args.label:
        require_drawtext(args.ffmpeg)

    out = os.path.abspath(os.path.expanduser(args.out))
    print("%d input file(s) -> %s" % (len(inputs), out))
    if not args.dry_run:
        os.makedirs(out, exist_ok=True)

    manifest, manifest_path = load_manifest(out)
    used = {n.lower() for n in os.listdir(out)} if os.path.isdir(out) else set()
    card = not args.no_card
    card_no = next_card_number(out, args.start) if card else args.start

    plan = []
    for path in inputs:
        if card:
            prev = manifest.get(path)
            if prev and os.path.exists(os.path.join(out, prev)):
                name = prev
            else:
                name = "MOV%05d.avi" % card_no
                card_no += 1
        else:
            name = safe_name(path, used)
        plan.append((path, os.path.join(out, name)))

    log = None if args.dry_run else open(os.path.join(out, args.log), "a")
    mf = None if args.dry_run else open(manifest_path, "a")

    def say(msg):
        print(msg)
        if log:
            log.write(msg + "\n")
            log.flush()

    done = skipped = 0
    failed = []
    for i, (path, dest) in enumerate(plan, 1):
        tag = "[%d/%d]" % (i, len(plan))
        if os.path.exists(dest) and not args.force:
            say("%s skip (exists) %s  <- %s"
                % (tag, os.path.basename(dest), os.path.basename(path)))
            skipped += 1
            continue
        if args.dry_run:
            say("%s %s -> %s" % (tag, path, dest))
            continue

        say("%s %s -> %s" % (tag, os.path.basename(path), os.path.basename(dest)))
        tmpdir = tempfile.mkdtemp(prefix="kids-projector-",
                                  dir=os.path.dirname(dest))
        tmp = os.path.join(tmpdir, os.path.basename(dest))
        try:
            err = encode_one(path, tmp, args.quality, args.stretch,
                             args.ffmpeg, debug=args.debug_argv)
            if err:
                failed.append((path, err))
                say("    FAILED: " + err.replace("\n", " | "))
                continue
            move_file(tmp, dest)
            if args.fix_thumbnail:
                tidx = choose_thumbnail_frame(
                    dest, args.thumb_skip, args.thumb_window,
                    args.black_threshold, args.ffmpeg)
                if tidx is not None:
                    terr = replace_first_frame(dest, tidx)
                    if terr:
                        say("    thumbnail: " + terr)
                    else:
                        say("    thumbnail: frame 0 was black, "
                            "using frame %d (%.2f s)" % (tidx, tidx / float(FPS)))
            if args.label:
                labelled_from = dest if args.label_card else path
                ltxt = clean_label(
                    os.path.splitext(os.path.basename(labelled_from))[0])
                lerr = label_avi_frame(dest, ltxt, args.quality, args.ffmpeg)
                say("    label: " + (lerr or ltxt))
        except OSError as exc:
            failed.append((path, "write failed: %s" % exc))
            say("    FAILED: write failed: %s" % exc)
            continue
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

        if mf:
            mf.write("%s\t%s\n" % (path, os.path.basename(dest)))
            mf.flush()
        done += 1
        say("    ok  %s  (%.1f MB)" % (os.path.basename(dest),
                                       os.path.getsize(dest) / 1e6))

    if mf:
        mf.close()
    if log:
        log.close()
    print("\n%d converted, %d skipped, %d failed" % (done, skipped, len(failed)))
    for p, why in failed:
        print("  FAILED %s: %s" % (p, why))
    return 1 if failed else 0


def cmd_decode(args):
    files = []
    for raw in args.paths:
        p = os.path.abspath(os.path.expanduser(raw))
        if os.path.isfile(p):
            files.append(p)
        elif os.path.isdir(p):
            files += find_inputs([p], args.recursive)
        else:
            sys.exit("not found: %s" % raw)
    if not files:
        sys.exit("no files to decode")
    out = os.path.abspath(os.path.expanduser(args.out)) if args.out else None
    if out and not args.dry_run:
        os.makedirs(out, exist_ok=True)

    done = failed = 0
    for i, path in enumerate(files, 1):
        stem = os.path.splitext(os.path.basename(path))[0]
        dest = os.path.join(out or os.path.dirname(path), stem + ".decoded.avi")
        tag = "[%d/%d]" % (i, len(files))
        if os.path.exists(dest) and not args.force:
            print("%s skip (exists) %s" % (tag, os.path.basename(dest)))
            continue
        if args.dry_run:
            print("%s %s -> %s" % (tag, path, dest))
            continue
        err = decode_one(path, dest, force=args.force)
        if err:
            failed += 1
            print("%s FAILED %s: %s" % (tag, os.path.basename(path), err))
            continue
        done += 1
        print("%s %s -> %s (%.1f MB)" % (tag, os.path.basename(path),
                                         os.path.basename(dest),
                                         os.path.getsize(dest) / 1e6))
    print("\n%d decoded, %d failed" % (done, failed))
    return 1 if failed else 0


def cmd_thumbnail(args):
    files = [p for p in find_inputs(args.paths, args.recursive)
             if p.lower().endswith(".avi")]
    if not files:
        sys.exit("no AVI files found")
    if args.label:
        require_drawtext(args.ffmpeg)

    fixed = kept = failed = labeled = 0
    for i, path in enumerate(files, 1):
        tag = "[%d/%d]" % (i, len(files))
        name = os.path.basename(path)
        notes = []
        idx = choose_thumbnail_frame(path, args.thumb_skip, args.thumb_window,
                                     args.black_threshold, args.ffmpeg)
        if idx is None:
            kept += 1
        elif args.dry_run:
            notes.append("would use frame %d (%.2f s)" % (idx, idx / float(FPS)))
        else:
            err = replace_first_frame(path, idx)
            if err:
                failed += 1
                print("%s FAILED %s: %s" % (tag, name, err))
                continue
            fixed += 1
            notes.append("frame 0 -> frame %d (%.2f s)" % (idx, idx / float(FPS)))
        if args.label:
            text = label_text_for(args, path)
            if args.dry_run:
                notes.append("would label %r" % text)
            else:
                lerr = label_avi_frame(path, text, args.quality, args.ffmpeg)
                notes.append("label: " + (lerr or text))
                if not lerr:
                    labeled += 1
        print("%s %s  %s" % (tag, name,
                             "; ".join(notes) if notes else "frame 0 ok"))
    print("\n%d fixed, %d labeled, %d ok, %d failed"
          % (fixed, labeled, kept, failed))
    return 1 if failed else 0


def cmd_info(args):
    for raw in args.paths:
        path = os.path.abspath(os.path.expanduser(raw))
        if not os.path.isfile(path):
            print("%s: not a file" % raw)
            continue
        with open(path, "rb") as fh:
            buf = fh.read()
        print("== %s  (%d bytes)" % (path, len(buf)))
        if movi_span(buf) is None:
            print("   not a RIFF/AVI with a movi list")
            continue
        for line in riff_tree(buf):
            print("   " + line)
        video = audio = zeros = 0
        for fourcc, _off, size in payload_chunks(buf):
            if fourcc == b"00dc":
                video += 1
            elif fourcc == b"01wb":
                audio += 1
            if size == 0:
                zeros += 1
        scrambled = payload_is_scrambled(buf)
        print("   chunks: %d video, %d audio, %d zero-size" % (video, audio, zeros))
        print("   payload: %s" % {True: "obfuscated (device recording)",
                                 False: "plaintext",
                                 None: "undecidable"}[scrambled])
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_name,width,height,r_frame_rate,sample_rate,channels",
             "-of", "csv=p=0", path], capture_output=True, text=True)
        for line in (r.stdout or "").strip().splitlines():
            print("   stream: " + line)
    return 0


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------

def _add_paths(p):
    p.add_argument("paths", nargs="+", help="files and/or directories")
    p.add_argument("-r", "--recursive", action="store_true",
                   help="descend into subdirectories")


def _add_thumb_args(p):
    """Options shared by `encode` and `thumbnail`."""
    p.add_argument("--no-label", dest="label", action="store_false",
                   help="do not draw the file name on the thumbnail "
                        "(skips the drawtext requirement)")
    p.add_argument("--label-card", action="store_true",
                   help="label with the MOVnnnnn name, not the source name")
    p.add_argument("-q", "--quality", type=int, default=MJPEG_Q,
                   help="MJPEG quality, lower is better (default %d)" % MJPEG_Q)
    p.add_argument("--thumb-skip", type=float, default=8.0,
                   help="seconds to skip when frame 0 is black (default 8)")
    p.add_argument("--thumb-window", type=float, default=10.0,
                   help="how far past --thumb-skip to look (default 10)")
    p.add_argument("--black-threshold", type=float, default=16.0,
                   help="mean luma 0-255 below which a frame counts as "
                        "black (default 16)")
    p.add_argument("--ffmpeg", default="ffmpeg",
                   help="ffmpeg binary to use (default: ffmpeg on PATH)")
    p.set_defaults(label=True)


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog=os.path.basename(sys.argv[0]),
        description="Kids' projector video toolkit: encode videos for the "
                    "device, repair thumbnails, decode device recordings.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("encode",
                       help="transcode files/directories for the device")
    _add_paths(e)
    e.add_argument("-o", "--out", default=".", help="output directory (default .)")
    e.add_argument("--no-card", action="store_true",
                   help="name outputs from the source instead of MOVnnnnn.avi")
    e.add_argument("--start", type=int, default=1,
                   help="first MOV number (default 1; continues above existing)")
    e.add_argument("-f", "--force", action="store_true",
                   help="overwrite existing outputs")
    e.add_argument("--stretch", action="store_true",
                   help="scale to %dx%d ignoring aspect instead of letterboxing"
                        % (WIDTH, HEIGHT))
    e.add_argument("--no-fix-thumbnail", dest="fix_thumbnail",
                   action="store_false",
                   help="leave frame 0 as-is even if it is all black")
    e.add_argument("--dry-run", action="store_true",
                   help="print the plan, encode nothing")
    e.add_argument("--log", default="kids_projector_toolkit.log",
                   help="log file inside the output directory")
    e.add_argument("--debug-argv", action="store_true",
                   help="print each ffmpeg command line before running it")
    _add_thumb_args(e)
    e.set_defaults(func=cmd_encode, fix_thumbnail=True)

    d = sub.add_parser("decode",
                       help="undo recorder obfuscation on device files")
    _add_paths(d)
    d.add_argument("-o", "--out", default=None,
                   help="output directory (default: beside each input)")
    d.add_argument("-f", "--force", action="store_true",
                   help="decode even if the payload already looks like plaintext")
    d.add_argument("--dry-run", action="store_true",
                   help="list what would be decoded")
    d.set_defaults(func=cmd_decode)

    t = sub.add_parser("thumbnail",
                       help="swap an all-black first frame for a later one "
                            "and draw the file name on it")
    _add_paths(t)
    t.add_argument("--dry-run", action="store_true",
                   help="report what would change")
    _add_thumb_args(t)
    t.set_defaults(func=cmd_thumbnail)

    i = sub.add_parser("info", help="print container and stream facts")
    i.add_argument("paths", nargs="+")
    i.set_defaults(func=cmd_info)

    args = ap.parse_args(argv)
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()

