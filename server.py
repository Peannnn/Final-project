"""Local computer-vision server for the Campus Parking prototype."""
from __future__ import annotations

import math
import logging
import os
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
from flask import Flask, Response, jsonify, request, send_from_directory
from dotenv import load_dotenv
from supabase import create_client
from ultralytics import YOLO

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
MODEL_NAME = "yolo26n.pt"
VEHICLES = {2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}
ALLOWED = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 300 * 1024 * 1024
lock = threading.RLock()
model_lock = threading.Lock()
detector = None
worker = None
stop_event = threading.Event()
state = {
    "capacity": 120, "occupied": 84, "entry_direction": "ltr", "exit_direction": "rtl", "threshold": 90,
    "active": False, "source": "none", "status": "Ready", "error": "",
    "jpeg": None, "jpeg_seq": 0, "updated_at": None, "events": [],
}

supabase_url = os.getenv("SUPABASE_URL")
supabase_key = os.getenv("SUPABASE_SECRET_KEY") or os.getenv("SUPABASE_KEY")
supabase = create_client(supabase_url, supabase_key) if supabase_url and supabase_key else None


def _database_warning(action, exc):
    logging.warning("Supabase %s failed: %s", action, exc)


def save_parking_state():
    if supabase is None:
        return
    with lock:
        saved = {
            "id": 1,
            "capacity": state["capacity"],
            "occupied": state["occupied"],
            "entry_direction": state["entry_direction"],
            "exit_direction": state["exit_direction"],
            "threshold": state["threshold"],
            "updated_at": state["updated_at"],
        }
    try:
        supabase.table("parking_state").upsert(saved).execute()
    except Exception as exc:
        _database_warning("save", exc)


def save_vehicle_event(direction, label, created_at):
    if supabase is None:
        return
    try:
        supabase.table("vehicle_events").insert({
            "direction": direction,
            "label": label,
            "created_at": created_at,
        }).execute()
    except Exception as exc:
        _database_warning("event insert", exc)


def clear_saved_events():
    if supabase is None:
        return
    try:
        supabase.table("vehicle_events").delete().gte("id", 1).execute()
    except Exception as exc:
        _database_warning("event clear", exc)


def load_saved_data():
    if supabase is None:
        return
    try:
        saved_state = supabase.table("parking_state").select("*").eq("id", 1).limit(1).execute().data
        if saved_state:
            for key in ("capacity", "occupied", "entry_direction", "exit_direction", "threshold", "updated_at"):
                if key in saved_state[0]:
                    state[key] = saved_state[0][key]
        else:
            save_parking_state()

        saved_events = supabase.table("vehicle_events").select(
            "direction,label,created_at"
        ).order("created_at", desc=True).limit(10).execute().data
        state["events"] = []
        for event in saved_events:
            timestamp = datetime.fromisoformat(event["created_at"].replace("Z", "+00:00")).astimezone()
            state["events"].append({
                "direction": event["direction"],
                "label": event["label"],
                "time": timestamp.strftime("%I:%M:%S %p").lstrip("0"),
            })
    except Exception as exc:
        _database_warning("load (check that supabase_schema.sql has been run)", exc)


def get_detector():
    global detector
    if detector is None:
        with model_lock:
            if detector is None:
                detector = YOLO(MODEL_NAME)
    return detector


def public_state():
    with lock:
        result = {k: v for k, v in state.items() if k not in {"jpeg", "jpeg_seq"}}
        result["available"] = max(0, state["capacity"] - state["occupied"])
        return result


def count_vehicle(direction, label):
    now = datetime.now().astimezone()
    with lock:
        if direction == "in":
            state["occupied"] = min(state["capacity"], state["occupied"] + 1)
        else:
            state["occupied"] = max(0, state["occupied"] - 1)
        state["updated_at"] = now.isoformat(timespec="seconds")
        state["events"].insert(0, {
            "direction": direction, "label": label,
            "time": now.strftime("%I:%M:%S %p").lstrip("0"),
        })
        del state["events"][10:]
    save_parking_state()
    save_vehicle_event(direction, label, now.isoformat(timespec="seconds"))


def stop_source():
    global worker
    stop_event.set()
    old_worker = worker
    if old_worker and old_worker.is_alive() and old_worker is not threading.current_thread():
        old_worker.join(timeout=2)
    with lock:
        state.update(active=False, source="none", status="Stopped", jpeg=None, jpeg_seq=0, error="")


def start_source(source, kind, name):
    global worker, stop_event
    stop_source()
    stop_event = threading.Event()
    with lock:
        # Keep the recent activity log when switching to another camera or video.
        state.update(active=True, source=kind, status="Loading local detector…", error="", jpeg=None, jpeg_seq=0)
    worker = threading.Thread(
        target=process_source, args=(source, kind, name, stop_event),
        daemon=True, name="parking-detection",
    )
    worker.start()


def process_source(source, kind, name, local_stop):
    capture = None
    try:
        model = get_detector()
        capture = cv2.VideoCapture(int(source) if kind == "camera" else str(source))
        if not capture.isOpened():
            raise RuntimeError("Could not open the selected camera or video.")
        if kind == "camera":
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
        if not math.isfinite(fps) or fps <= 0:
            fps = 30.0
        frame_stride = max(1, min(4, math.ceil(fps / 15.0))) if kind == "video" else 1
        video_frame_interval = frame_stride / fps if kind == "video" else 0
        with lock:
            state["status"] = "Detecting locally" if kind == "camera" else "Analyzing video locally"

        tracks = {}
        next_id = 1
        frame_no = 0
        source_frame_no = 0
        while not local_stop.is_set():
            frame_started = time.monotonic()
            ok, frame = capture.read()
            if not ok:
                break
            source_frame_no += 1
            if kind == "video" and source_frame_no % frame_stride:
                continue
            # Large 4K stock clips are expensive to decode, infer on, and stream.
            # Keep enough detail for vehicle detection while limiting each side to 1280 px.
            raw_height, raw_width = frame.shape[:2]
            scale = min(1.0, 1280 / max(raw_width, raw_height))
            if scale < 1.0:
                frame = cv2.resize(frame, (int(raw_width * scale), int(raw_height * scale)), interpolation=cv2.INTER_AREA)
            frame_no += 1
            height, width = frame.shape[:2]
            line_x = width // 2
            margin = max(8, int(width * 0.015))
            result = model.predict(
                frame, imgsz=512, conf=0.40, classes=list(VEHICLES), verbose=False
            )[0]
            detections = []
            if result.boxes is not None:
                for box in result.boxes:
                    class_id = int(box.cls[0].item())
                    x1, y1, x2, y2 = (int(value) for value in box.xyxy[0].tolist())
                    detections.append({
                        "x": (x1 + x2) / 2, "y": (y1 + y2) / 2,
                        "box": (x1, y1, x2, y2), "label": VEHICLES[class_id],
                        "class_id": class_id, "score": float(box.conf[0].item()),
                    })

            matched = set()
            # A tighter, class-aware match keeps a nearby parked car from
            # stealing the track of a moving vehicle.
            max_distance = max(80, int(width * 0.15))
            for item in detections:
                best_id, best_distance = None, math.inf
                for track_id, track in tracks.items():
                    if (track_id in matched or frame_no - track["seen"] > 8
                            or track["class_id"] != item["class_id"]):
                        continue
                    distance = math.hypot(item["x"] - track["x"], item["y"] - track["y"])
                    if distance < best_distance and distance < max_distance:
                        best_id, best_distance = track_id, distance
                if best_id is None:
                    best_id = next_id
                    next_id += 1
                    side = -1 if item["x"] < line_x - margin else 1 if item["x"] > line_x + margin else 0
                    tracks[best_id] = {
                        "x": item["x"], "y": item["y"], "seen": frame_no,
                        "counted": False, "class_id": item["class_id"],
                        "origin_x": item["x"], "moving": False,
                        "side": side or None, "side_anchor_x": item["x"],
                        "candidate_side": None, "candidate_frames": 0, "age": 1,
                    }
                track = tracks[best_id]
                track["age"] += 1
                track["moving"] = track["moving"] or abs(item["x"] - track["origin_x"]) >= width * 0.02
                side = -1 if item["x"] < line_x - margin else 1 if item["x"] > line_x + margin else 0
                if side and track["side"] is not None and side != track["side"]:
                    if track["candidate_side"] == side:
                        track["candidate_frames"] += 1
                    else:
                        track["candidate_side"] = side
                        track["candidate_frames"] = 1
                    enough_travel = abs(item["x"] - track["side_anchor_x"]) >= width * 0.035
                    if (not track["counted"] and track["moving"]
                            and track["candidate_frames"] >= 2 and enough_travel):
                        moving_right = side == 1
                        with lock:
                            entry_direction = state["entry_direction"]
                            exit_direction = state["exit_direction"]
                        movement = "ltr" if moving_right else "rtl"
                        if movement == entry_direction:
                            count_vehicle("in", item["label"])
                        elif movement == exit_direction:
                            count_vehicle("out", item["label"])
                        else:
                            # If both settings point the same way, leave the
                            # unmatched crossing uncounted instead of guessing.
                            track["counted"] = True
                            track["side"] = side
                            track["side_anchor_x"] = item["x"]
                            track["candidate_side"] = None
                            track["candidate_frames"] = 0
                            continue
                        track["counted"] = True
                        track["side"] = side
                        track["side_anchor_x"] = item["x"]
                        track["candidate_side"] = None
                        track["candidate_frames"] = 0
                elif side:
                    track["candidate_side"] = None
                    track["candidate_frames"] = 0
                    track["side"] = side
                    track["side_anchor_x"] = item["x"]

                track.update(x=item["x"], y=item["y"], seen=frame_no)
                matched.add(best_id)
                # Parked vehicles remain available to the tracker but are
                # omitted from the live overlay until they visibly move.
                if not track["moving"]:
                    continue
                x1, y1, x2, y2 = item["box"]
                color = (88, 224, 177)
                cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
                caption = f"{item['label']} {item['score']:.0%}"
                cv2.rectangle(frame, (x1, max(0, y1 - 24)), (x1 + 150, y1), color, -1)
                cv2.putText(frame, caption, (x1 + 5, max(16, y1 - 7)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (10, 30, 22), 2)

            tracks = {key: value for key, value in tracks.items() if frame_no - value["seen"] <= 8}
            cv2.line(frame, (line_x, 0), (line_x, height), (255, 180, 90), 2)
            cv2.putText(frame, "COUNT LINE", (min(line_x + 8, max(0, width - 120)), 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 210, 150), 2)
            info = public_state()
            cv2.rectangle(frame, (0, 0), (width, 40), (15, 25, 39), -1)
            cv2.putText(frame, f"{info['occupied']} / {info['capacity']} vehicles  |  {info['available']} spaces", (12, 27), cv2.FONT_HERSHEY_SIMPLEX, 0.68, (240, 245, 250), 2)
            ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if ok:
                with lock:
                    state["jpeg"] = jpeg.tobytes()
                    state["jpeg_seq"] += 1
            if kind == "video":
                remaining = video_frame_interval - (time.monotonic() - frame_started)
                if remaining > 0:
                    local_stop.wait(remaining)

        with lock:
            if not local_stop.is_set():
                state.update(active=False, status="Video complete" if kind == "video" else "Camera ended")
    except Exception as exc:
        with lock:
            state.update(active=False, status="Error", error=str(exc))
    finally:
        if capture is not None:
            capture.release()
        if kind == "video":
            try:
                os.unlink(str(source))
            except OSError:
                pass


@app.get("/")
def home():
    return send_from_directory(ROOT, "index.html")


@app.get("/client.js")
def client_script():
    return send_from_directory(ROOT, "client.js")


@app.get("/api/status")
def api_status():
    return jsonify(public_state())


@app.post("/api/settings")
def api_settings():
    data = request.get_json(silent=True) or {}
    try:
        with lock:
            if "capacity" in data:
                state["capacity"] = max(1, min(5000, int(data["capacity"])))
                state["occupied"] = min(state["occupied"], state["capacity"])
            if "occupied" in data:
                state["occupied"] = max(0, min(state["capacity"], int(data["occupied"])))
            if data.get("entry_direction") in {"ltr", "rtl"}:
                state["entry_direction"] = data["entry_direction"]
            if data.get("exit_direction") in {"ltr", "rtl"}:
                state["exit_direction"] = data["exit_direction"]
            if "threshold" in data:
                state["threshold"] = max(1, min(100, int(data["threshold"])))
    except (TypeError, ValueError):
        return jsonify(error="Settings must contain valid numbers."), 400
    save_parking_state()
    return jsonify(public_state())


@app.post("/api/upload")
def api_upload():
    upload = request.files.get("video")
    if not upload or not upload.filename:
        return jsonify(error="Choose a video file first."), 400
    extension = Path(upload.filename).suffix.lower()
    if extension not in ALLOWED:
        return jsonify(error="Use MP4, MOV, M4V, AVI, MKV, or WebM."), 400
    handle = tempfile.NamedTemporaryFile(delete=False, suffix=extension, prefix="parking_demo_")
    handle.close()
    upload.save(handle.name)
    start_source(handle.name, "video", Path(upload.filename).name)
    return jsonify(ok=True, status="Uploaded to this computer for local detection.")


@app.post("/api/camera/start")
def api_camera_start():
    data = request.get_json(silent=True) or {}
    try:
        index = max(0, min(12, int(data.get("camera_index", 0))))
    except (TypeError, ValueError):
        return jsonify(error="Camera index must be a number."), 400
    start_source(index, "camera", f"Camera {index}")
    return jsonify(ok=True, status="Starting local camera detection.")


@app.get("/api/cameras")
def api_cameras():
    cameras = []
    for index in range(6):
        cap = cv2.VideoCapture(index)
        if cap.isOpened():
            cameras.append({"index": index, "label": f"Camera {index}"})
        cap.release()
    return jsonify(cameras=cameras)


@app.post("/api/stop")
def api_stop():
    stop_source()
    return jsonify(ok=True)


@app.post("/api/reset")
def api_reset():
    with lock:
        state["occupied"] = 0
        state["events"] = []
        state["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    save_parking_state()
    clear_saved_events()
    return jsonify(public_state())


@app.post("/api/manual")
def api_manual():
    direction = (request.get_json(silent=True) or {}).get("direction")
    if direction not in {"in", "out"}:
        return jsonify(error="Direction must be 'in' or 'out'."), 400
    count_vehicle(direction, "demo vehicle")
    return jsonify(public_state())


@app.post("/api/events/clear")
def api_clear_events():
    with lock:
        state["events"] = []
    clear_saved_events()
    return jsonify(ok=True)


@app.get("/video_feed")
def video_feed():
    def generate():
        last_sent = -1
        while True:
            with lock:
                jpeg, sequence = state["jpeg"], state["jpeg_seq"]
            if jpeg and sequence != last_sent:
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
                last_sent = sequence
            else:
                time.sleep(0.025)
    return Response(generate(), mimetype="multipart/x-mixed-replace; boundary=frame")


load_saved_data()


if __name__ == "__main__":
    # Local-only server: uploaded videos and camera frames remain on this machine.
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
