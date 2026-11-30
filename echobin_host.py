#!/usr/bin/env python3
"""
EchoBin - laptop side.

Receives the microphone audio streamed by the ESP32 (UDP port 5005) and can:

  monitor   show the live sound level (check that the mic works)
  record    record a long WAV from the ESP32 mic into raw/<label>/ for training
  live      detect impacts, classify them with model_v2.joblib, and tell the
            ESP32 which bin to open
  cmd       send one command to the ESP32 (calibrate servos, test, ping)

Examples
  python echobin_host.py monitor
  python echobin_host.py record --label glass --item bottle1
  python echobin_host.py cmd "SERVOS 45 135 90"
  python echobin_host.py cmd TEST
  python echobin_host.py live --dry-run        (classify only, servos stay still)
  python echobin_host.py live                  (classify and sort)

Install:  pip install numpy librosa joblib scikit-learn==1.6.1 tensorflow tensorflow-hub
(monitor, record and cmd only need numpy.)
The bundled model was serialized with scikit-learn 1.6.1; use that version
for `live` to avoid scikit-learn model compatibility warnings.
Allow Python through the firewall for incoming UDP ports 5005 and 5007 if asked.
For Telegram phone alerts, set ECHOBIN_TELEGRAM_BOT_TOKEN and
ECHOBIN_TELEGRAM_CHAT_ID in the environment before running `live`.
"""
import argparse
import csv
import os
import queue
import socket
import struct
import threading
import time
import urllib.parse
import urllib.request
import wave
from pathlib import Path

import numpy as np

AUDIO_PORT = 5005
CMD_PORT = 5006
TELEMETRY_PORT = 5007
SR = 16000
BLOCK = 512

MIN_THRESHOLD = 0.01    # same floor as the training cutter
BG_MULTIPLIER = 8       # an impact must be this many times louder than the background
CONF_MIN = 0.40         # below this confidence the item goes to the reject bin
SORT_COOLDOWN = 5.5     # chute, doors, 3 s drop, close, and return cycle
LOG_FILE = "detections.csv"
LEVEL_LOG_FILE = "bin_levels.csv"


class TelemetryReceiver(threading.Thread):
    """Receives bin level updates and full alerts from the ESP32."""

    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", TELEMETRY_PORT))

    def run(self):
        new_file = not Path(LEVEL_LOG_FILE).exists()
        with open(LEVEL_LOG_FILE, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if new_file:
                writer.writerow(["time", "type", "bin", "percent", "distance_mm"])
            while True:
                data, _ = self.sock.recvfrom(512)
                message = data.decode("ascii", errors="replace").strip()
                parts = message.split()
                if len(parts) != 4 or parts[0] not in ("LEVEL", "FULL"):
                    print("ESP32 telemetry:", message)
                    continue
                kind, bin_name, percent, distance = parts
                try:
                    percent_value, distance_value = int(percent), int(distance)
                except ValueError:
                    print("Invalid ESP32 telemetry:", message)
                    continue
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                writer.writerow([stamp, kind, bin_name, percent_value, distance_value])
                f.flush()
                print(f"{kind}: {bin_name} bin {percent_value}% ({distance_value} mm)")
                if kind == "FULL":
                    send_telegram_alert(bin_name, percent_value)


def send_telegram_alert(bin_name, percent):
    """Send an alert if both Telegram settings are supplied as environment variables."""
    token = os.environ.get("ECHOBIN_TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("ECHOBIN_TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Telegram not configured; set ECHOBIN_TELEGRAM_BOT_TOKEN and "
              "ECHOBIN_TELEGRAM_CHAT_ID to enable phone alerts.")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": f"EchoBin alert: the {bin_name} bin is {percent}% full.",
    }).encode("utf-8")
    try:
        with urllib.request.urlopen(url, data=body, timeout=10) as response:
            if response.status != 200:
                print("Telegram alert request failed with HTTP", response.status)
    except Exception:
        # Do not print the request URL: it contains the bot token.
        print("Could not send Telegram alert. Check laptop internet and bot settings.")


# ----------------------------------------------------------------- receiving
class AudioReceiver(threading.Thread):
    """Receives UDP audio packets: 4-byte sequence number + int16 samples."""

    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        self.sock.bind(("0.0.0.0", AUDIO_PORT))
        self.q = queue.Queue()
        self.esp_ip = None
        self.lost = 0
        self._last = None

    def run(self):
        while True:
            data, addr = self.sock.recvfrom(4096)
            if len(data) < 8:
                continue
            n = (len(data) - 4) // 2
            seq = struct.unpack_from("<I", data, 0)[0]
            pcm = np.frombuffer(data, dtype="<i2", count=n, offset=4).astype(np.float32) / 32768.0
            self.esp_ip = addr[0]
            if self._last is not None:
                gap = (seq - self._last - 1) & 0xFFFFFFFF
                if 0 < gap < 20:                       # fill small gaps with silence
                    self.lost += gap
                    for _ in range(gap):
                        self.q.put(np.zeros(BLOCK, dtype=np.float32))
            self._last = seq
            self.q.put(pcm)


def start_receiver():
    rx = AudioReceiver()
    rx.start()
    return rx


def get_block(rx, timeout=1.0):
    try:
        return rx.q.get(timeout=timeout)
    except queue.Empty:
        print("No audio received. Check: ESP32 powered, Wi-Fi name/password, "
              "same network as this laptop, firewall allows UDP 5005.")
        return None


def wait_for_esp(rx, timeout=15):
    print("Waiting for the ESP32 audio stream...")
    t_end = time.time() + timeout
    while rx.esp_ip is None and time.time() < t_end:
        time.sleep(0.1)
    if rx.esp_ip is None:
        raise SystemExit("No audio from the ESP32. Check Wi-Fi, power and firewall (UDP 5005).")
    print("ESP32 found at", rx.esp_ip)
    return rx.esp_ip


def rms(x):
    return float(np.sqrt(np.mean(np.square(x))))


def calibrate(rx, seconds=2.0):
    print(f"Measuring background noise ({seconds:.0f} s, stay quiet)...")
    levels, t_end = [], time.time() + seconds
    while time.time() < t_end:
        blk = get_block(rx)
        if blk is not None:
            levels.append(rms(blk))
    if not levels:
        raise SystemExit("No audio received during calibration.")
    thr = max(float(np.median(levels)) * BG_MULTIPLIER, MIN_THRESHOLD)
    print(f"Impact threshold: {thr:.4f}")
    return thr


def send_cmd(ip, text, wait_reply=False, timeout=5.0):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(text.encode(), (ip, CMD_PORT))
        if wait_reply:
            try:
                data, _ = s.recvfrom(256)
                return data.decode(errors="ignore")
            except socket.timeout:
                return None
    finally:
        s.close()
    return None


# ------------------------------------------------------------------ monitor
def cmd_monitor(args):
    rx = start_receiver()
    wait_for_esp(rx)
    print("Level meter (Ctrl+C to stop). Tap or drop something near the mic.")
    peak, t_last = 0.0, time.time()
    try:
        while True:
            blk = get_block(rx)
            if blk is None:
                continue
            peak = max(peak, float(np.abs(blk).max()))
            if time.time() - t_last >= 0.25:
                bar = "#" * int(min(peak, 1.0) * 50)
                warn = "  CLIPPING! lower MIC_GAIN" if peak > 0.98 else ""
                print(f"{peak:5.2f} |{bar}{warn}")
                peak, t_last = 0.0, time.time()
    except KeyboardInterrupt:
        print("\nStopped. packets lost:", rx.lost)


# ------------------------------------------------------------------- record
def cmd_record(args):
    rx = start_receiver()
    wait_for_esp(rx)
    out_dir = Path(args.raw_dir) / args.label
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"esp32_{args.item}.wav"
    if out.exists():
        out = out_dir / f"esp32_{args.item}_{int(time.time())}.wav"

    thr = calibrate(rx)
    print(f"Recording '{args.label}' item '{args.item}'. Drop the item about 10 times, "
          "waiting 2 seconds between drops. Ctrl+C to stop and save.\n")

    frames, drops, cooldown = [], 0, 0.0
    peak, t_last = 0.0, time.time()
    try:
        while True:
            blk = get_block(rx)
            if blk is None:
                continue
            frames.append(blk)
            now = time.time()
            peak = max(peak, float(np.abs(blk).max()))
            if now > cooldown and rms(blk) > thr:
                drops += 1
                cooldown = now + 0.5
            if now - t_last >= 2:
                warn = "  <- CLIPPING, lower MIC_GAIN" if peak > 0.98 else ""
                print(f"drops detected: {drops}   peak level: {peak:.2f}   "
                      f"packets lost: {rx.lost}{warn}")
                peak, t_last = 0.0, now
    except KeyboardInterrupt:
        pass

    if not frames:
        raise SystemExit("Nothing recorded.")
    audio = np.concatenate(frames)
    pcm = np.clip(audio * 32767, -32768, 32767).astype("<i2")
    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())
    print(f"\nSaved {out}  ({len(audio) / SR:.1f} s, {drops} drops detected)")
    print(f"Upload it to Google Drive: trash_sound/raw/{args.label}/")


# --------------------------------------------------------------------- live
def cmd_live(args):
    import joblib
    import librosa
    import tensorflow_hub as hub

    bundle = joblib.load(args.model)
    model, classes = bundle["model4"], bundle["classes"]
    print("Classes:", classes)
    print("Loading YAMNet (first run downloads it)...")
    yamnet = hub.load("https://tfhub.dev/google/yamnet/1")

    # These two functions must match the training notebook exactly.
    def features(clip):
        mfcc = librosa.feature.mfcc(y=clip, sr=SR, n_mfcc=20)
        return np.concatenate([
            mfcc.mean(axis=1), mfcc.std(axis=1),
            [librosa.feature.zero_crossing_rate(clip).mean(),
             librosa.feature.spectral_centroid(y=clip, sr=SR).mean(),
             np.abs(clip).max()]
        ])

    def yam_embed(clip):
        _, emb, _ = yamnet(clip.astype(np.float32))
        return emb.numpy().mean(axis=0)

    def predict(clip):
        x = np.concatenate([features(clip), yam_embed(clip)]).reshape(1, -1)
        probs = model.predict_proba(x)[0]
        i = int(probs.argmax())
        return classes[i], float(probs[i]), probs

    def cut_clip(seg):
        env = librosa.feature.rms(y=seg, frame_length=512, hop_length=128)[0]
        s = int(env.argmax()) * 128 - int(0.1 * SR)
        s = max(0, min(s, len(seg) - SR))
        return seg[s:s + SR]

    rx = start_receiver()
    telemetry = TelemetryReceiver()
    telemetry.start()
    esp_ip = wait_for_esp(rx)
    if not args.dry_run:
        print("Ping ESP32:", send_cmd(esp_ip, "PING", wait_reply=True))
    thr = calibrate(rx)

    log_new = not Path(LOG_FILE).exists()
    log = open(LOG_FILE, "a", newline="")
    writer = csv.writer(log)
    if log_new:
        writer.writerow(["time", "predicted", "confidence", "sent_to_bin"])

    print("\nReady. Drop an item (Ctrl+C to stop).\n")
    buf = np.zeros(0, dtype=np.float32)
    trigger_at, cooldown_until = None, 0.0
    try:
        while True:
            blk = get_block(rx)
            if blk is None:
                continue
            buf = np.concatenate([buf, blk])

            if trigger_at is None:
                if len(buf) > 4 * SR:
                    buf = buf[-4 * SR:]
                if time.time() > cooldown_until and rms(blk) > thr:
                    trigger_at = len(buf) - len(blk)
            elif len(buf) - trigger_at >= int(1.3 * SR):
                seg = buf[max(0, trigger_at - int(0.2 * SR)): trigger_at + int(1.3 * SR)]
                label, conf, probs = predict(cut_clip(seg))
                bin_name = label if conf >= CONF_MIN else "reject"
                detail = "  ".join(f"{c}:{p:.2f}" for c, p in zip(classes, probs))
                print(f"{time.strftime('%H:%M:%S')}  {label.upper():8s} ({conf:.0%})  "
                      f"-> bin: {bin_name}   [{detail}]")
                writer.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), label, f"{conf:.3f}", bin_name])
                log.flush()

                if not args.dry_run:
                    send_cmd(esp_ip, f"SORT {bin_name}")

                # ignore the noise of the servos moving, then clear old audio
                t_end = time.time() + (0.5 if args.dry_run else SORT_COOLDOWN)
                while time.time() < t_end:
                    try:
                        rx.q.get(timeout=0.1)
                    except queue.Empty:
                        pass
                buf = np.zeros(0, dtype=np.float32)
                trigger_at = None
                cooldown_until = time.time() + 0.5
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        log.close()


# ---------------------------------------------------------------------- cmd
def cmd_cmd(args):
    rx = start_receiver()
    ip = wait_for_esp(rx)
    reply = send_cmd(ip, args.text, wait_reply=True, timeout=10.0)
    print("ESP32 replied:", reply)


# --------------------------------------------------------------------- main
def main():
    p = argparse.ArgumentParser(description="EchoBin laptop side")
    sub = p.add_subparsers(dest="mode", required=True)

    sub.add_parser("monitor", help="show live sound level").set_defaults(func=cmd_monitor)

    r = sub.add_parser("record", help="record a WAV from the ESP32 mic")
    r.add_argument("--label", required=True, choices=["glass", "metal", "paper", "plastic"])
    r.add_argument("--item", required=True, help="item name, e.g. bottle1")
    r.add_argument("--raw-dir", default="raw")
    r.set_defaults(func=cmd_record)

    l = sub.add_parser("live", help="classify impacts and sort")
    l.add_argument("--model", default="model_v2.joblib")
    l.add_argument("--dry-run", action="store_true", help="classify only, do not move servos")
    l.set_defaults(func=cmd_live)

    c = sub.add_parser("cmd", help="send one command to the ESP32")
    c.add_argument("text", help='e.g. "SERVOS 90 90 90", "SORT glass", TEST, HOME, PING, LEVELS')
    c.set_defaults(func=cmd_cmd)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
