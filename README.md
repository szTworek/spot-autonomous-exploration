# Spot Autonomous Exploration

Autonomous object search for the Boston Dynamics Spot robot. The operator shows the system a few photos of an
object; Spot explores an unknown indoor area on its own, recognises the object in its camera images and
reports where it is.

![Spot searching for an object, side by side with the operator console](docs/media/demo.gif)

*Left: the robot in the lab. Right: the operator console (occupancy map, probability map, five body cameras). Sped up 6×.*

Full run in real time:

https://github.com/user-attachments/assets/8bab26de-493c-4ee5-bcbf-1619d50e0978

## How it works

- **Object model from a few photos.** 5–10 reference photos, masks proposed automatically (SAM),
  DINOv2 patch features turned into object/background prototypes. No network training, no manual labelling.
- **Occupancy map.** Spot's Local Grid is merged into a 40 × 40 m grid with 10 cm cells, in the odometry frame.
- **Probability map.** Every second, each camera pixel gets P(object), is projected onto the grid using depth,
  and updates a per-cell Bayesian search belief.
- **Next viewpoint.** The control loop (every 0.25 s) picks the reachable viewpoint with the best chance of
  detecting the object, plans a path (Dijkstra) and sends velocity commands.
- **Verification.** A suspicious cell is checked from at least two positions before the robot reports FOUND.

![System flow: preparation, connection, search loops and end states](docs/media/system-flow.png)

```mermaid
flowchart LR
  spot["Spot robot<br/>motion, obstacle avoidance<br/>cameras + depth, Local Grid"]
  backend["Backend (operator laptop, GPU)<br/>Python, FastAPI, PyTorch"]
  web["Web app (phone or laptop)<br/>React, TypeScript"]
  spot <-- "gRPC (Spot SDK)" --> backend
  backend <-- "REST + WebSocket" --> web
```

No code runs on the robot. The backend holds the lease and E-Stop for the whole session; velocity commands
expire after 0.6 s, so a dropped Wi-Fi link never leaves the robot moving.

## Screenshots

| Reference photos | Automatic masks |
|---|---|
| ![Reference photos of the object](docs/media/reference-photos.jpg) | ![Mask editor](docs/media/mask-editor.jpg) |
| **Verifying a candidate** | **Object found** |
| ![Robot approaching a candidate](docs/media/verify-candidate.jpg) | ![Result screen with the object circled](docs/media/object-found.jpg) |

![Masks proposed automatically for eight reference photos](docs/media/object-masks.png)

The UI is in Polish.

## Quick start

### Without a robot (mock mode)

The web app replays a mission recorded from the real exploration engine on a simulated Spot.

```bash
cd web
npm install
npm run mock        # http://localhost:5173
```

### With Spot

Requirements: Docker with an NVIDIA GPU (for object detection), the laptop on Spot's Wi-Fi.

```bash
cp .env.example .env                  # VISION=on, uncomment the COMPOSE_* lines for GPU
cp backend/.env.example backend/.env  # SPOT_HOSTNAME, SPOT_USERNAME, SPOT_PASSWORD
docker compose up --build             # backend on :8000

cd web
npm install
npm run prod                          # proxies /api to the backend
```

Open `http://<laptop-ip>:5173` on a phone or laptop, connect to the robot, add photos of the object and start
the search. Details of every mode: [web/README.md](web/README.md).

## Tests

```bash
cd backend
python -m unittest discover -s tests
```

Object-model tests need the vision dependencies (`requirements-vision.txt` and PyTorch).

## Repository layout

| Path | Contents |
|---|---|
| `backend/routers/` | HTTP and WebSocket API |
| `backend/services/autonomous_exploration/` | occupancy map, goal selection, search modes, mission engine |
| `backend/services/camera_mapping/` | camera thread, pixel → grid projection, search belief |
| `backend/services/object_probability/` | masks (SAM), DINOv2 features, object model |
| `backend/services/manual_control/` | joystick control |
| `backend/mock/` | backend replay mode |
| `web/` | operator web app and mock recordings |
| `poc_ml/` | prototype notebooks (search strategy, ML pipeline) |

## Authors

Albert Arnautov, Marcin Szulc, Szymon Tworek. Engineering thesis *Design and Implementation of a Mobile Robot
Control System Using Machine Learning Methods*, AGH University of Krakow, Faculty of Computer Science, 2026.
Supervisor: dr inż. Andrzej Brodzicki.
