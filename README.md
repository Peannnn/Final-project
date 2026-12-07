# Campus Parking Live — local detection prototype

The website is a dashboard. Vehicle detection runs on the computer hosting `server.py`; the browser sends an uploaded demo clip to that local server and displays the annotated output. The clip and camera frames are not sent to a cloud service.


Open Terminal in this folder and run:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python server.py
```

Open <http://127.0.0.1:5000>. The first camera or video start downloads the YOLO26n model weights to the computer. An internet connection is needed for the package/model download the first time; detection itself runs locally. Keep the Terminal window open while using the app. Press Control+C to stop the server.

## Use a connected camera

Click **Refresh cameras** and select a camera index. The local server can use webcams the computer exposes to OpenCV, including a phone only when the operating system exposes it as a webcam. On macOS, allow camera access for Terminal or the Python process when asked.

## Notes

- Supports cars, motorcycles, buses, and trucks.
- The demo uses a lightweight YOLO model and a position-based tracker. Parked vehicles are omitted from the overlay and do not count unless their tracked position makes a sustained crossing. Overlapping vehicles, low light, fast motion, or a camera angle that does not show cars crossing the line can still lead to missed or incorrect counts.
- This is a class-project prototype, not a production parking system. Validate it with recorded clips before presenting any accuracy figure.
- The built-in Flask server is intended for local demonstration, not public deployment.
