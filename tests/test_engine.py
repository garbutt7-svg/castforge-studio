"""Integration test: per-scene sources (shared inputs opened once), live scene switch with fade,
live hide/show and move of a source, Shorts copy, replay clip, two-platform relay, restart
with the stream continuing, and migration of 2.0 settings."""
import os, sys, time, subprocess, shutil, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from castforge.engine import *
from castforge.relay import Relay

OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/cftest"
shutil.rmtree(OUT, ignore_errors=True); os.makedirs(OUT)
ff = find_ffmpeg()
subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=300x150", "-frames:v", "1", f"{OUT}/logo.png"])
CAM = "lavfi:testsrc=size=640x480:rate=30"           # stands in for a webcam
cam = make_source("webcam", name="Cam", device=CAM)
logo = make_source("image", name="Logo", path=f"{OUT}/logo.png", x_pct=2, y_pct=2, w_pct=15, h_pct=13.3)
gameplay = Scene("Gameplay", [make_source("test", name="Game"), cam, logo,
                              make_source("text", text="CastForge Live"), make_source("clock")])
chatting = Scene("Just Chatting", [make_source("color", color="#203040"),
                                   make_source("webcam", name="Big cam", device=CAM, x_pct=10, y_pct=10, w_pct=60, h_pct=60),
                                   make_source("text", text="Just chatting", x_pct=72, y_pct=45, size_pct=5)])
brb = Scene("BRB", [make_source("color"), make_source("text", text="Be right back", centered=True, size_pct=8, box=False)])
s = Settings(scenes=[gameplay, chatting, brb], rec_folder=f"{OUT}/rec", rec_resolution="1080p (1920x1080)", rec_fps=30,
             rec_encoder="libx264", rec_bitrate_mbps=10, stream_encoder="libx264", stream_resolution="720p (1280x720)",
             stream_fps=30, stream_bitrate_kbps=2500, replay_encoder="libx264", replay_resolution="720p (1280x720)",
             replay_fps=30, replay_bitrate_kbps=4000, replay_seconds=6, vertical_enabled=True, vertical_mode="cam_top",
             vertical_encoder="libx264", vertical_bitrate_kbps=4000, mic_enabled=True,
             mic_device="lavfi:sine=f=440:r=48000", preview_width=640,
             destinations=[Destination("PlatA", "Custom RTMP", OUT, "streamA.flv"),
                           Destination("PlatB", "Custom RTMP", OUT, "streamB.flv")])
status, meters, stats = {}, {}, []
relay = Relay(ff, on_status=lambda n, st, info, kb: status.__setitem__(n, st))
relay.set_destinations(s.destinations)
rt = f"{OUT}/runtime"

def run(outputs, secs, offset=0.0, actions=None):
    b = build_command(s, outputs, ffmpeg=ff, runtime_dir=rt, relay_port=relay.port, ts_offset=offset,
                      filters=available_filters(ff))
    fcg = b.cmd[b.cmd.index("-filter_complex") + 1]
    print(f"  webcam opened {sum(CAM in x for x in b.cmd)}x for 3 uses | live scenes {sorted(b.live_scenes)}")
    sess = Session(b, on_stats=stats.append, on_meter=lambda n, p, r: meters.__setitem__(n, (p, r)),
                   on_log=lambda l: print("  LOG", l))
    sess.start(); t0 = time.time()
    for at, fn in (actions or []):
        time.sleep(max(0, at - (time.time() - t0))); fn(sess, b)
    time.sleep(max(0, secs - (time.time() - t0))); sess.stop()
    print(f"run {sorted(outputs)} exit={sess.proc.returncode} preview_frames={sess.frame_id}")
    return b

def fade_to(sess, idx):
    for v in (-0.5, -1): sess.send("eq@fade", "brightness", v)
    sess.send("eq@fade", "saturation", 0); sess.send("streamselect@scn", "map", idx)
    sess.send("eq@fade", "saturation", 1)
    for v in (-0.5, 0): sess.send("eq@fade", "brightness", v)

def hide_logo(sess, b):
    logo.visible = False
    W, H, _ = b.canvas; bw, bh = b.overlays[(0, logo.id)]
    x, y = overlay_pos(logo, W, H, bw, bh); sess.send(f"overlay@o0_{logo.id}", "x", x)

def move_cam(sess, b):
    cam.x_pct, cam.y_pct = 40, 40
    W, H, _ = b.canvas; bw, bh = b.overlays[(0, cam.id)]
    x, y = overlay_pos(cam, W, H, bw, bh)
    sess.send(f"overlay@o0_{cam.id}", "x", x); sess.send(f"overlay@o0_{cam.id}", "y", y)

b1 = run({"record", "stream", "replay", "preview"}, 12,
         actions=[(3, lambda ss, b: fade_to(ss, 1)), (5.5, lambda ss, b: fade_to(ss, 2)), (8, lambda ss, b: fade_to(ss, 0)),
                  (9.5, hide_logo), (10, move_cam)])
print("speed:", stats[-1]["speed"] if stats else None, "relay:", status, "meters:", list(meters))
clip = save_replay(ff, f"{rt}/replay", 6, f"{OUT}/rec/clip.mp4")
logo.visible = True
run({"stream", "preview"}, 4, offset=12.0)
time.sleep(2); relay.close(); time.sleep(1)

def probe(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height",
                        "-show_entries", "format=duration", "-of", "json", p], capture_output=True, text=True)
    j = json.loads(r.stdout or "{}"); v = [x for x in j.get("streams", []) if x["codec_type"] == "video"]
    return f"{os.path.basename(p)}: {v[0]['width']}x{v[0]['height']} {float(j['format']['duration']):.1f}s" if v else f"{p}: BAD"
for p in [f for k, f in b1.files] + [clip, f"{OUT}/streamA.flv", f"{OUT}/streamB.flv"]:
    print(" ", probe(p))
main = [f for k, f in b1.files if k == "main"][0]
dur = float(json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", main],
                                      capture_output=True, text=True).stdout)["format"]["duration"])
for i, frac in enumerate((0.15, 0.37, 0.6, 0.97)):
    subprocess.run([ff, "-v", "error", "-y", "-ss", str(dur * frac), "-i", main, "-frames:v", "1", "-vf", "scale=400:-2",
                    f"{OUT}/shot_{i}.png"])
subprocess.run([ff, "-v", "error", "-y", "-ss", str(dur * 0.15), "-i", [f for k, f in b1.files if k == "vertical"][0],
                "-frames:v", "1", "-vf", "scale=-2:400", f"{OUT}/shot_v.png"])

# migration of 2.0 settings
old = {"source_type": "test", "webcam_enabled": True, "webcam_device": "Cam X", "image_enabled": True,
       "image_path": "/x.png", "texts": [{"text": "Hi"}, {"kind": "clock", "all_scenes": True}],
       "scenes": [{"name": "Gameplay", "kind": "capture"}, {"name": "BRB", "kind": "color", "text": "BRB"}]}
m = Settings.from_dict(old)
print("migrated:", [(sc.name, [x.kind for x in sc.sources]) for sc in m.scenes])
