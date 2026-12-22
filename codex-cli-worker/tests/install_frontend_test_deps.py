"""Install the shipped frontend and dependencies imported by HA service schemas."""
import importlib.resources
import json
import subprocess
import sys

domains = (
    "frontend", "camera", "conversation", "tts", "ffmpeg", "media_player",
    "calendar", "todo", "recorder", "assist_pipeline", "hassio",
)
requirements = set()
for domain in domains:
    manifest = importlib.resources.files("homeassistant").joinpath("components", domain, "manifest.json")
    requirements.update(json.loads(manifest.read_text()).get("requirements", []))
# The test plugin starts Home Assistant's Bluetooth fixtures, and pip takes the newest library for them, which can be too
# new for this Home Assistant. Its own list of versions decides, for the packages above too.
requirements.add("habluetooth")
constraints = importlib.resources.files("homeassistant").joinpath("package_constraints.txt")
subprocess.check_call([sys.executable, "-m", "pip", "install", "-c", str(constraints), *sorted(requirements)])
