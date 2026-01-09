#! /usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = [
# ]
# ///

import argparse
import csv
import hashlib
import shutil
import subprocess
import sys
import tempfile
import time

from dataclasses import dataclass
from pathlib import Path

YT_DLP = shutil.which("yt-dlp")
FFMPEG = shutil.which("ffmpeg")
FFMPEG_LOG_LEVELS = set(["quiet", "error", "warning", "info", "verbose", "debug"])
FFMPEG_DEFAULT_ARGS = ["-hide_banner", "-loglevel", "info"]

STORAGE_DIR = Path(__file__).parent.joinpath("storage").resolve()

class CmdFailedException(Exception):
    def __init__(self, cmd):
        self.cmd = cmd
        super().__init__(f"Command failed: {self.cmd}")

class COLORS:
    BLUE           = '\033[34m'
    LIGHT_GRAY     = '\033[37m'
    RESET          = '\033[0m'

def path_with_new_name(path, name):
    """Return a new path whose name ends with NAME."""
    new_name = path.with_name("%s%s%s" % (path.stem, name, path.suffix))
    new_name.unlink(missing_ok=True)
    return new_name

def runcmd(cmd, log):
    """Run a command and log the output."""
    log(f"running command:\n  {' '.join(cmd)}")
    start = time.perf_counter()
    result = subprocess.Popen(
        cmd,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1)
    log(cmd_start=True)
    for line in result.stdout:
        log(line, end="")
    result.wait()
    elapsed = time.perf_counter() - start
    log(cmd_end=True)
    log(f"Elapsed seconds: {elapsed:.2f}")
    if result.returncode != 0:
        raise CmdFailedException(cmd)
    else:
        return result

_IN_CMD = False
def to_stdout(s="", end="\n", cmd_start=False, cmd_end=False):
    """Log to terminal."""
    global _IN_CMD
    if cmd_start:
        _IN_CMD = True
        print(COLORS.LIGHT_GRAY)
    elif cmd_end:
        _IN_CMD = False
        print(COLORS.RESET)
    elif _IN_CMD:
        print(s, end=end)
    else:
        print(COLORS.BLUE + s + COLORS.RESET, end=end)

class Video:
    """Represents a full video."""
    def __init__(self, yt_id, log=to_stdout):
        self.yt_id = yt_id
        self.base = STORAGE_DIR / self.yt_id
        self.base.mkdir(parents=True, exist_ok=True)
        self.log = log
    def full_video_path(self):
        return self.base / "full_video.mp4"
    def download_cmd(self):
        return [YT_DLP,
               #"-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
               "--merge-output-format", "mp4",
               "-o", str(self.base / "full_video.%(ext)s"),
               self.yt_id]
    def download_full_video(self):
        if self.full_video_path().exists():
            self.log(f"Video already exists: {self.full_video_path()}, skipping downloading")
            return
        runcmd(self.download_cmd(), self.log)

class TimingSheet:
    """Container to hold a list of timings with helper methods."""
    def __init__(self, timings):
        self.timings = timings[:]
        self.timings.sort(key=lambda t: (t.start, t.end))
    def sha(self):
        result = hashlib.sha256()
        for t in self.timings:
            result.update(f"{t.start}:{t.end}".encode('utf-8'))
        return result.hexdigest()
    def has_slowmo(self):
        return any(t.is_slowmo() for t in self.timings)
    @staticmethod
    def from_file(path):
        with Path(path).open("r", encoding="utf-8") as fp:
            timings = [
                Timing(row['start'], row['end'], row['comment'])
                for row in csv.DictReader(fp)]
            return TimingSheet(timings)

@dataclass
class Timing:
    """Dataclass to hold the start time and end time of a clip within a video."""
    start: str
    end: str
    comment: str
    def name(self):
        return f"{self.start}_{self.end}".replace(":", "")
    def is_slowmo(self):
        return "slowmo" in self.comment

class HighlightReel:
    """Generate clips from the timing sheet and join them to create
    the final highlights video."""
    def __init__(self, video, timing_sheet, log=to_stdout, title=None):
        self.video = video
        self.timing_sheet = timing_sheet
        self.log = log
        self.title = title
        self.path = self.video.base / "clips"
        self.path.mkdir(parents=True, exist_ok=True)
        sha = self.timing_sheet.sha()
        self.reel_path = self.path / sha
        self.reel_path.mkdir(parents=True, exist_ok=True)
        self.final_video_input_path = self.reel_path / "final-video-input.txt"
        self.final_video_path = self.reel_path / "highlights.mp4"
        self.clips = []
    def extract_clips(self):
        self.clips = []
        for i, timing in enumerate(self.timing_sheet.timings):
            clip = self.path / ("%s.mp4" % timing.name())
            self.clips.append(clip)
            if clip.exists():
                clip.unlink(missing_ok=True)
            cmd = [
                FFMPEG,
                *FFMPEG_DEFAULT_ARGS,
                "-i", str(self.video.full_video_path()),
                "-ss", timing.start,
                "-to", timing.end,
                "-c:v", "libx264",
                "-c:a", "aac",
                str(clip)]
            runcmd(cmd, self.log)
            if i == 0 and self.title:
                add_title(clip, self.title, self.log)
            if timing.is_slowmo():
                create_slowmo_clip(clip, self.log)
    def render(self):
        self.extract_clips()
        join_videos(self.clips, self.final_video_path,
                    log=self.log, re_encode=self.timing_sheet.has_slowmo())

def create_slowmo_clip(clip, log):
    new_name = path_with_new_name(clip, "-slowmo")
    cmd = [
        FFMPEG,
        *FFMPEG_DEFAULT_ARGS,
        "-i", str(clip),
        "-filter_complex", "[0:v]setpts=2.0*PTS[v]; [0:a]volume=0[a]",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264",
        "-c:a", "aac",
        str(new_name)]
    runcmd(cmd, log)
    clip.unlink()
    new_name.rename(clip)

def add_title(clip, title, log=to_stdout):
    """Add title to the given clip."""
    new_name = path_with_new_name(clip, "-with-title")
    cmd = [
        FFMPEG,
        *FFMPEG_DEFAULT_ARGS,
        "-i", str(clip),
        "-vf", f"drawtext=text='{title}':fontsize=48:box=1:boxcolor=black:fontcolor=green:x=(w-text_w)/2:y=h-text_h:enable='between(t,0,5)'",
        "-codec:a", "copy", str(new_name)
    ]
    log(f"adding title to clip={clip}, title={repr(title)}")
    runcmd(cmd, log)
    clip.unlink(missing_ok=True)
    new_name.rename(clip)

def join_videos(clips, final_video_path, re_encode=False, log=to_stdout):
    """Combine the clips and place it in the final_video_path."""
    final_video_path.unlink(missing_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete_on_close=False,
                                     suffix=".ffmpeg-clips") as fp:
        for clip in clips:
            fp.write(f"file '{clip}'\n")
        fp.close()
        log(f"Joining video from file {fp.name}")
        cmd = [
            FFMPEG,
            *FFMPEG_DEFAULT_ARGS,
            '-f', 'concat',
            '-safe', '0',
            '-i', fp.name,
            # If there is a slow-mo clip,
            # then we must re-encode and not just copy:
            # https://stackoverflow.com/questions/72131096/ffmpeg-concat-creating-corrupted-video-part-media-info-provided
            *([] if re_encode else ['-c', 'copy']),
            str(final_video_path),
        ]
        runcmd(cmd, log)

def main(args):
    global STORAGE_DIR

    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", action="store_true", default=False, help="Output a sample args to get started")
    parser.add_argument("--storage_dir", help="Path to storage directory")
    parser.add_argument("--join", nargs=argparse.REMAINDER, help="Join rest of video files")
    parser.add_argument("--title", help="Set the title of the video.")
    parser.add_argument("--yt_id", help="The yt_id of the video.")
    parser.add_argument("--timings_file", help="The path of the timings files to extract.")
    args = parser.parse_args()

    if args.sample:
        print("# Sample run")
        print("uv run ~/dev/python/yt_highlights/yt_h.py \\\n"
              "\t--yt_id YT_ID \\\n"
              "--timings timing.txt \\\n"
              " --title=\"the title to appear on the video\" \\\n"
              "--storage_dir=.")
        print("# Sample timings file")
        print("start,end,comment")
        print("00:04,00:11,nice shot")
        print("00:07,00:10,slowmo")
        print("# if word 'slowmo' is in a comment, the clip is generated as a slow-motion clip")
        sys.exit(0)

    if not YT_DLP:
        sys.exit("yt-dlp is not available")
    if not FFMPEG:
        sys.exit("ffmpeg is not available")

    if args.join:
        join_videos([Path(x).absolute() for x in args.join], Path("./Final.mp4"))
    else:
        if not args.yt_id:
            sys.exit("YT_ID is required")
        if not args.storage_dir:
            if Path(args.yt_id).exists():
                args.storage_dir = "."
        if args.storage_dir:
            STORAGE_DIR = Path(args.storage_dir).resolve()
        print(f"storage dir is {STORAGE_DIR}")
        video = Video(args.yt_id)
        video.download_full_video()
        if args.timings_file:
            timing_sheet = TimingSheet.from_file(args.timings_file)
            reel = HighlightReel(video, timing_sheet, title=args.title)
            reel.render()

if __name__ == "__main__":
    main(sys.argv[1:])
