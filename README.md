<h1 align="center">realtime-transcribe</h1>

<p align="center">
<b>Live speech to text over WebSocket that knows when you've stopped talking.</b><br/>
Self-hosted. Stream audio in, get partial and final transcripts back.
</p>

<p align="center">
<img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat&logo=python&logoColor=white"/>
<img alt="WebSocket" src="https://img.shields.io/badge/WebSocket-service-010101?style=flat&logo=socketdotio&logoColor=white"/>
<img alt="FunASR" src="https://img.shields.io/badge/FunASR-SenseVoice-FF6F00?style=flat"/>
<img alt="Docker" src="https://img.shields.io/badge/Docker-ready-2496ED?style=flat&logo=docker&logoColor=white"/>
<img alt="Render" src="https://img.shields.io/badge/Deploy-Render-46E3B7?style=flat&logo=render&logoColor=black"/>
</p>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/demo-dark.png">
  <img alt="The browser demo: a transcript where each finished turn shows how long after silence it committed, a silence gauge, and live stats" src="docs/demo-light.png" width="900">
</picture>
</p>

<p align="center"><sub>The browser demo in demo mode (scripted text). Each turn commits well before the 1.5 s timer.</sub></p>

## Why

Most live transcription ends a turn with a fixed silence timer. Set it short and people get cut off mid-sentence. Set it long and every answer feels slow.

This service uses the timer only as a hard limit. After 300 ms of silence it asks a small turn-detection model, [vogent-turn](https://github.com/vogent/vogent-turn), whether the speaker is actually done. If yes, the transcript is committed right away. If not, it keeps waiting, up to the 1.5 s limit.

Transcription itself runs on [FunASR](https://github.com/modelscope/FunASR).

## Try it

**See the UI in one command.** No model download, no microphone:

```bash
make demo
```

Open `http://localhost:3000/?demo` and press the mic. Without make: `python3 -m http.server 3000 -d examples/browser`.

**Run the real thing.** You need Python 3.12.

```bash
make install   # create .venv and install dependencies
make dev       # start the WebSocket service and the browser demo together
```

When the terminal shows `[service] Model ready.` and `[service] Listening on ws://0.0.0.0:8765`, open `http://localhost:3000` and start talking. Ctrl+C stops both.

The first run downloads the speech model from ModelScope, which takes a while.

### Turn detection needs a Hugging Face token

Turn detection uses the gated [`vogent/Vogent-Turn-80M`](https://huggingface.co/vogent/Vogent-Turn-80M) model. Request access, then pass your token:

```bash
HF_TOKEN=hf_xxx make dev
```

Without a token, or before access is granted, the service still runs. It logs that turn detection is unavailable and ends every turn on the `SILENCE_MS` timer.

If port 3000 is taken, use `DEMO_PORT=3001 make dev`.

## How it works

```mermaid
flowchart LR
    mic["Microphone<br/>16 kHz audio"] -->|"256 ms chunks over WebSocket"| svc["Service"]
    svc --> asr["FunASR"]
    asr -->|"about every 1 s while you speak"| partial(["partial transcript"])
    svc -->|"silence for 300 ms"| turn["vogent-turn<br/>last 8 s of audio, current text,<br/>other speaker's last line"]
    turn -->|"turn finished"| final(["final transcript"])
    svc -->|"silence reaches 1.5 s"| final
```

1. The client sends 256 ms chunks of 16 kHz mono Int16 PCM, hex encoded, over the WebSocket.
2. Each chunk's RMS level is compared with `RMS_THRESHOLD` to tell speech from silence.
3. With the default offline model, the service re-transcribes the buffered audio every 4 chunks (about 1 s) while you speak and sends a `partial`. Streaming models can send a partial on every chunk.
4. A watchdog runs every 100 ms. Once silence reaches `TURN_DEBOUNCE_MS` (300 ms), it passes the last `TURN_AUDIO_WINDOW_S` seconds of audio, the current transcript and the other speaker's last line (`prev_line`) to vogent-turn. It re-checks at most every 300 ms.
5. If the model's end-of-turn probability reaches `TURN_PROB_THRESHOLD` (0.5), the service sends a `final` and clears the buffer. If it never does, `SILENCE_MS` (1500 ms) forces the `final`.

`prev_line` gives the model the other side of the conversation. In an interview, a pause after "My phone number is" should not end the answer, and knowing the question was "What is your phone number" helps the model see that.

## Models and what they need

Sizes below were measured on a 10-core Mac.

### The two models

- SenseVoiceSmall turns speech into text. It is an 893 MB file with 234 million parameters, run through FunASR.
- Vogent-Turn-80M decides whether a pause means the speaker is done. It is 302 MB on disk, about 80 million parameters.
- SenseVoiceSmall downloads from ModelScope on the first run.
- Vogent-Turn is gated on Hugging Face. Request access and set `HF_TOKEN`, or the service falls back to the silence timer.

### What it takes to run

- No GPU. Both models run on CPU.
- RAM was about 1.2 GB after one session on a Mac. Plan for 2 to 4 GB on Linux, which usually reports more.
- Model files take about 1.2 GB of disk. The Python environment adds about 1.3 GB, and PyTorch alone is 558 MB.
- The Docker image is bigger than that, because it bakes in the SenseVoice model.
- CPU speed sets how fast partials arrive. The service transcribes about once a second, one request at a time.
- Both models load before the port opens, so start-up takes a while. The first run also downloads them.

### Picking a host

- A 512 MB free instance is too small.
- 2 GB of RAM is borderline. 4 GB is comfortable.
- All sessions share one model, so more sessions slow each other down. They don't use much more memory.
- Render steps are in [Deploy to Render](#deploy-to-render).

## The browser demo

`examples/browser/` is a small page with no build step and no dependencies. It records your mic at 16 kHz, streams it to the service and shows the result.

| | |
|---|---|
| **Silence gauge** | Fills while you are quiet, with marks at the turn check (300 ms) and the timer limit (1.5 s). Freezes when a turn commits |
| **Commit time** | Every turn shows how long after silence it committed, and how much earlier than the timer |
| **Question field** | Sets `prev_line` live, so you can see how context changes where a turn ends |
| **Language, copy, clear** | Pick a language, copy the transcript, start fresh |
| **Service check** | The header shows whether the service is reachable, and the transcript area changes to match. If it is down, you see how to start it |
| **Live and Demo** | The switch in the header flips between the real service and a scripted demo that needs no service or microphone. `?demo` in the address does the same |
| **Settings** | The WebSocket URL, language and question are remembered in your browser. `?ws=wss://host` overrides the URL |

The gauge and commit times are measured in your browser from the mic level, so they are close to, not identical to, what the service sees. The 1.5 s and 300 ms marks assume the default `SILENCE_MS` and `TURN_DEBOUNCE_MS`.

## Commands

| Command | What it does |
|---|---|
| `make install` | Create `.venv` and install dependencies |
| `make dev` | Start the service and the browser demo together |
| `make run` | Start only the service on `ws://localhost:8765` |
| `make example` | Serve only the browser demo on `http://localhost:3000` (or `$DEMO_PORT`) |
| `make demo` | Serve the demo UI in scripted mode. No venv or model needed |
| `make test` | Run the deploy config tests |
| `make clean` | Remove `__pycache__` directories |

Without make:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

Then serve the demo from a second terminal: `python -m http.server 3000 -d examples/browser`.

## WebSocket protocol

All messages are JSON with a `type` field. Wait for `ready` before sending audio.

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Service
    S-->>C: ready
    C->>S: start (language, prev_line)
    loop while recording
        C->>S: audio (hex PCM chunk)
        S-->>C: partial
    end
    Note over C,S: speaker pauses
    S-->>C: final
    C->>S: end
```

### Client to service

| Type | When | Fields |
|---|---|---|
| `start` | Once after `ready` (optional) | `language` overrides the server default. `prev_line` is the other speaker's last line, used by turn detection |
| `context` | Whenever the other speaker says something new | `prev_line` replaces the current context. Send `""` to clear it |
| `audio` | Continuously while recording | `data`: hex-encoded audio chunk (format below) |
| `end` | When recording stops | Transcribes any buffered audio and sends the last `final` |

```json
{ "type": "start", "language": "en", "prev_line": "What is your phone number" }
{ "type": "context", "prev_line": "Tell me about a time you disagreed with a teammate" }
{ "type": "audio", "data": "1a2b3c..." }
{ "type": "end" }
```

Audio chunks are 16,000 Hz, mono, signed 16-bit little-endian PCM. Send 4096 samples (256 ms) per chunk: 8192 bytes, or 16,384 hex characters. The partial timing assumes this chunk size.

### Service to client

| Type | Meaning |
|---|---|
| `ready` | Connection is open. Start sending audio |
| `partial` | Transcript so far for the current turn. It can change on the next update |
| `final` | One finished turn, sent after turn detection, the `SILENCE_MS` limit, or `end` |
| `timeout` | `SESSION_TIMEOUT` was reached. The connection closes next |
| `error` | The message was not valid JSON, had an unknown `type`, or carried audio that isn't hex |

```json
{ "type": "partial", "text": "hello how are" }
{ "type": "final", "text": "Hello, how are you?" }
{ "type": "error", "message": "data must be hex-encoded int16 PCM" }
```

## Configuration

Everything is set through environment variables. `.env.example` lists the basic ones.

| Variable | Default | Description |
|---|---|---|
| `PORT` | `8765` | WebSocket and health check port |
| `MODEL_ID` | `iic/SenseVoiceSmall` | FunASR model (see below) |
| `LANGUAGE` | `en` | Default language: `en`, `zh`, `ja`, `ko`, `yue` or `auto` |
| `SILENCE_MS` | `1500` | Silence in ms that always forces a `final`, with or without turn detection |
| `RMS_THRESHOLD` | `0.01` | RMS level below which audio counts as silence |
| `SESSION_TIMEOUT` | `600` | Maximum session length in seconds, counted from connect. The service then sends `timeout` and closes the connection |
| `HF_TOKEN` | *(none)* | Hugging Face token with access to `vogent/Vogent-Turn-80M` |
| `TURN_DETECTION_ENABLED` | `true` | Set to `false` to use only the `SILENCE_MS` timer |
| `TURN_MODEL_ID` | `vogent/Vogent-Turn-80M` | Turn-detection model on Hugging Face |
| `TURN_MODEL_REVISION` | *(none)* | Pin a specific model revision |
| `TURN_COMPILE_MODEL` | `false` | Run `torch.compile` on the turn model: slower startup, faster checks |
| `TURN_PROB_THRESHOLD` | `0.5` | End-of-turn probability needed to send a `final` |
| `TURN_DEBOUNCE_MS` | `300` | Silence before the first turn check, and the minimum gap between checks |
| `TURN_AUDIO_WINDOW_S` | `8` | Seconds of recent audio sent to the turn model (8 s is its maximum) |

```bash
PORT=9000 LANGUAGE=auto HF_TOKEN=hf_xxx make run
```

### Choosing a speech model

| `MODEL_ID` | Mode | Languages | Latency |
|---|---|---|---|
| `iic/SenseVoiceSmall` (default) | Offline | en, zh, ja, ko, yue | ~1 s |
| `paraformer-zh-streaming` | Streaming | zh only | ~250 ms |

## Deploy to Render

`render.yaml` defines a Docker web service on the `standard` plan with `/health` as its health check. FunASR and PyTorch are too heavy for Render's free instances.

1. In Render, choose **New > Blueprint** and connect this repository (`main` branch).
2. Confirm the `realtime-transcribe` service.
3. Add `HF_TOKEN` under the service's environment variables. The blueprint doesn't set it, so without it the service runs with the silence timer only.

For a manual setup, pick the Docker runtime with `./Dockerfile`, context `.`, and health check path `/health`. Leave the build and start commands empty; the Dockerfile runs `python main.py`.

Check the deployment:

```bash
curl https://<your-render-service>.onrender.com/health
# {"status":"ok","service":"realtime-transcribe"}
```

Clients connect over `wss://<your-render-service>.onrender.com`.

To turn on keepalive pings, add a repository secret `RENDER_SERVICE_URL=https://<your-render-service>.onrender.com`. The keepalive workflow then pings `/health` every 10 minutes. GitHub only runs scheduled workflows from the default branch, and you can also start it from the Actions tab.

## What's in the repo

| Path | What it is |
|---|---|
| `main.py`, `app/` | The WebSocket service: transcription, silence detection and turn detection |
| `examples/browser/` | The browser demo: `index.html`, `style.css`, `app.js`, and `worklet.js` for mic capture |
| `docs/` | Screenshots used in this README |
| `Dockerfile`, `render.yaml` | Container build and a Render blueprint for hosting |
| `.github/workflows/render-keepalive.yml` | Pings the hosted service every 10 minutes |
| `tests/` | Tests for the deploy config (the transcription logic has no tests yet) |

## Good to know

- **No authentication.** Anyone who can reach the port can open a session. Put it behind a proxy or private network before exposing it.
- **Offline model latency.** The default model re-transcribes buffered audio, so partials arrive about once a second, not word by word.

## Requirements

- Python 3.12
- PyTorch 2.0 or later, on CPU or CUDA
- Everything else is in `requirements.txt`
