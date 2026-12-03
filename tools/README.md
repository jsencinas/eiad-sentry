# ESP32-CAM simulator

`laptop_cam_server.py` publishes a laptop webcam (or a looped video file) as an MJPEG stream, the same format the ESP32-CAM serves. Use it to test the detector without the camera:

```
[Laptop]                                        [Raspberry Pi]
webcam -> laptop_cam_server.py  ---- WiFi ---->  ppe_detector.py --source http://LAPTOP_IP:8081/stream
```

## Publish the camera

**Requirements:** Python 3 and a webcam (only OpenCV is needed, no Flask).

```
pip install opencv-python
python tools/laptop_cam_server.py
```

**Check that it works:** open this in the laptop browser

```
http://localhost:8081/stream
```

If you see your camera live, the server is fine (`http://localhost:8081/` redirects there too). Leave the terminal open; stop it with `Ctrl+C`.

**Options:**

| Option | Default | Notes |
|---|---|---|
| `--camera` | `0` | Webcam index. If it doesn't open or opens the wrong camera, try `1` or `2`. A video file path also works and is played in a loop (handy without a webcam). |
| `--width` / `--height` | `640` / `480` | Similar to the ESP32-CAM. |
| `--quality` | `70` | JPEG quality; lower it if the network is slow. |
| `--port` | `8081` | 8081 rather than 81 because on Linux and macOS ports below 1024 need admin rights. |
| `--host` | `0.0.0.0` | Accepts connections from other machines (the Pi). |

On startup the server prints the URLs to use from other devices (LAN and Tailscale IPs). Don't use `0.0.0.0` on the Pi: it only means "listen on every interface" and is not an address you can connect to.

**Find the laptop's IP** by hand if needed:

| System | Command |
|---|---|
| Windows | `ipconfig` (look for the WiFi adapter's "IPv4 Address") |
| macOS | `ipconfig getifaddr en0` |
| Linux | `hostname -I` |
| With Tailscale | `tailscale ip -4` |

## Common problems

| Symptom | Likely cause | Fix |
|---|---|---|
| The camera doesn't open or the image is black | Another app is using the webcam, or the index is different | Close Zoom, Teams or other apps; try `--camera 1` |
| The Pi can't connect | Laptop firewall, wrong IP or different networks | Allow port 8081 in the firewall (on Windows, accept the prompt for private networks); check the IP; try `ping` from the Pi |
| Delayed image | OpenCV queues frames when processing is slower than the video | `ppe_detector.py` reads the stream in a separate thread that keeps only the newest frame |
| Low fps | Webcam, busy WiFi or high JPEG quality | Lower `--quality` or the resolution on the simulator; move the laptop closer to the router |

## Security

The simulator listens on `0.0.0.0`, so anyone on the same network who knows the IP can watch the camera. Only use it on a trusted network (or pass `--host` with your Tailscale IP) and stop it when you are done testing.
